# Changelog

All notable changes to Vidette are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/) (pre-1.0: minor bumps may break).

## [Unreleased]

Development line `v0.2`: Vidette becomes an intent layer on top of Frigate and of folders
of clips ([ADR-0009](docs/architecture/adr/0009-intent-layer-over-frigate.md)). Not
released; no images published from it; the last release is v0.1.3.

### Added
- **Set up with a coding agent:** [skills/vidette-setup/SKILL.md](skills/vidette-setup/SKILL.md),
  linked from the README's quickstart. It walks Claude Code, Codex or another agent through
  the command-line install (tools, checkout, judge, camera address, bot, `serve.yaml`
  written from the household's own words, first test alert) and keeps every secret with
  the user: the camera's address, the bot token and API keys go into files the user fills
  in an editor, and the agent only runs Vidette's own commands, which scrub what they
  print. No network scan, no cloud judge, service or large download without the user's
  yes.
- **`vidette telegram chats`** prints the ids of the chats and topics that wrote to the
  bot and a ready `VIDETTE_TELEGRAM_ALLOWED_CHATS=` line. It needs only the token from
  the env file, works before the config does, and leaves the updates unconfirmed, so a
  later `vidette serve` still gets them. It replaces opening `getUpdates` in a browser,
  which left the token in the browser's history.
- **`vidette validate --env-file`**, as `serve` reads it: a config whose secrets are
  `${VAR}`s now checks out without exporting them into the shell.
- **A landing page** in `site/` ([site/README.md](site/README.md)): five screens, one
  static page with no scripts, web fonts or requests to other origins (a CSP says so),
  the first measured precision with its dataset size, and a `pages.yml` workflow that
  publishes it from `v0.2` once Pages is switched on. Its pictures are generated night
  frames of one imaginary installation's cameras, each labelled as generated, with the
  model and prompt in site/README.md; the README's top image is now a screenshot of the
  page's first screen (`docs/assets/hero.webp`). The privacy check allows images under
  `site/img/`.
- **The presence watch: a person who stands still near the house**
  ([ADR-0051](docs/architecture/adr/0051-a-person-standing-still-is-watched-from-the-ring.md),
  [docs/presence.md](docs/presence.md)). A camera records on motion, so a person who
  stops is in one short clip, then in nothing (15.12: a man stood by a fence across from
  the front door for at least a minute and a half between two street clips, each judged a
  passer-by). With `presence.cameras`, after a clip with a person serve looks at that
  camera's ring every 15 s at the place they stopped: the newest frame (1.4 to 2.9 s old,
  0.2 to 0.4 s to decode a 4K H.265 frame), a square around the place and the
  pre-filter's detector, which gave the standing man 0.65 to 0.86 there and 0.11 to 0.22
  on the whole picture. Only a person box at about the same place counts (never anything
  about how anyone looks), shapes already there before the clip never do; three looks
  without them end the stay, 20 minutes end a watch. While they stay, the camera's
  collector keeps the ring as 60 s clips (`presence.json`, like incident mode's file); a
  stay of a minute is judged once, again at most every 5 minutes, with frames enlarged on
  the person and a line saying how long they stood, through every rule of an ordinary
  alert, and the alert says it (🧍). Off by default. Costs: a look is one decode and one
  detection; one model call per judged clip; about 65 MB a minute of stay on a 4K camera.
- **Incident mode keeps the minute before the alert**
  ([ADR-0048](docs/architecture/adr/0048-incident-mode-keeps-the-minute-before.md),
  [docs/incidents.md](docs/incidents.md#incident-mode)). An alert writes `record_from`
  (its clip start − `incident.keep_before`, 1 min) beside `since`; the collectors keep the
  stretches before the alert out of their rings as clips of their own ("before the alert,
  from the ring", and "the ring held it only from …" when it no longer held all of it).
  `since`, the judge's line and the merge of two alerts are unchanged. A whole stay then
  starts where the person was first recorded.
- **The alarm: the cameras' sirens and spotlights from the bot**
  ([ADR-0047](docs/architecture/adr/0047-the-alarm-from-the-bot.md),
  [docs/telegram.md](docs/telegram.md#the-alarm)). With `alarm.cameras`, «🚨 Включить
  тревогу» under every alert and in `/status` asks once and then switches the siren (the
  camera's own, in its manual mode) and the spotlight of every alarm camera on, until
  someone taps «⏹ Выключить тревогу»: no timer. A camera that does not answer is named and
  the others go on; the status with ⏹ is pinned for every recipient; the cameras are told
  again every minute and both recipients reminded every five; the siren stops first and
  each spotlight is put back as it was. The state survives a restart (the cameras are told
  again and ⏹ is sent anew); who switched it and when is kept in `alarm.log`. Reolink
  cameras through `understanding.camera_ai.cameras`. Tested against stubs only; the
  cameras' read calls were checked live, their siren and light were never switched.
- **Sound, and a person's whole stay as one video**
  ([ADR-0046](docs/architecture/adr/0046-sound-and-the-whole-stay.md),
  [docs/other-cameras.md](docs/other-cameras.md#the-whole-stay)). The collector asks the
  camera for its sound and copies it into the ring, the clips, the early window and the
  MP4 (a camera without sound records as before; a sound MP4 cannot hold is dropped on
  the remux, never the clip); review excerpts, alert excerpts, each camera's own
  recording and the mosaic keep it (the mosaic: one camera's). Asked for «полное видео»,
  «от начала до конца», «целиком» in a reply to an alert, the bot sends one continuous
  video of the whole time a person was in view: the alert camera's person events chained
  while each starts within 60 s of the last, 5 s before to 30 s after, at most 20
  minutes; other cameras only with the same face; only what was recorded, back to back
  (1080 pixels and a hard cut for one camera; a mosaic cuts what no camera recorded),
  consecutive parts under 49 MB with the clock time each shows, and one message with the
  cameras, the span and what was skipped. `send_clips` takes `whole`.
  Budgets: sound is under 0.3 MB a minute per camera; a whole stay is encoded on request
  (57 s for seven minutes of one 4K camera).
- **Claude answers questions in the bot, and `/chat` chooses who answers**
  ([ADR-0044](docs/architecture/adr/0044-claude-answers-the-chat.md),
  [docs/assistant.md](docs/assistant.md#claude-the-anthropic-preset)). With
  `understanding.vlm.cloud.preset: anthropic`, `assistant.backend: cloud` is no longer
  refused: the assistant asks Claude through the Messages API with native tool use, the
  cloud judge's key, model and timeout, the tools and rules in the prompt cache. Each
  call's estimated cost counts in the cloud judge's day, so the chat stops at the same
  `max_usd_per_day` (with `on_budget: ask`, at the safety stop after «Продолжать») and
  never while the paid model is switched off; then, and whenever Claude cannot answer (no
  key, the network, an HTTP error, a refusal), the local model answers instead, once.
  `/chat` (`/чат`) shows who answers with two buttons, «Claude» and «Локальная», and a
  tap stores the choice in the database; `GET`/`PUT /api/v1/settings/assistant` do the
  same. While Claude answers the bot says «⏳ Смотрю записи…», without the local model's
  minutes. A cloud model hears the enrolled household's names only with
  `share_identities`, never a name given to an identity, a face or a frame. Tested
  against a stub of Anthropic's SDK; not run against Claude yet.
- **An early alert about a car waits for its whole clip**
  ([ADR-0045](docs/architecture/adr/0045-an-early-alert-about-a-car-waits-for-its-clip.md),
  a policy's `early_waits`, empty by default): the scenarios named there no longer wake
  anyone from the first seconds of a recording; the whole clip (with the second look)
  decides, and its "no" drops the alert before anyone is woken. A held alert is never
  lost: it goes out as it was when the clip gets no verdict, is still being recorded 60 s
  later, cannot be judged within 2 minutes, or a restart left it waiting.
  `vidette eval alerts` replays now include the second look (ADR-0042).
- **A second look before an alert goes out**
  ([ADR-0042](docs/architecture/adr/0042-a-second-look-before-an-alert.md),
  `understanding.judge.second_look`, off by default): a stronger cloud model judges every
  alert of a whole clip again over 8 frames of the whole clip; its sure "not an alert"
  stops it, its alert lends the alert its words. On a test deployment's 24-alert
  description eval it described 21 right and invented none (the cheap judge: 10 right, 8
  invented); on 62 rated alerts it took not-useful alerts from 20 to 15 and kept every
  useful one.
- **A near miss at the household's car, and only what the frames show**
  ([ADR-0041](docs/architecture/adr/0041-a-near-miss-at-our-car-and-what-the-frames-show.md)):
  `household_vehicle` also names a household vehicle another vehicle hits or passes within
  touching distance of; such an early window wakes at once even with nobody in view, and
  its frames are judged again first with the whole clip, so the alert keeps the moment it
  was about. The judge names a person's act (filming, looking into a car, a hand on a
  handle) only from two frames or more, and describes the biggest movement first.
- **A copy in the archive lets a clip near an alert go here, and the bot brings it back**
  ([ADR-0040](docs/architecture/adr/0040-a-copy-lets-a-clip-near-an-alert-go.md),
  [docs/archive.md](docs/archive.md#what-a-copy-lets-go-here)). Once the archive holds a
  verified copy older than `keep_local`, a clip kept only for being near an alert may go
  here, and a clip kept only for its faces gives up its video (its report, key frames and
  crops stay). This holds in the collector's pruner, in `keep_local` and in early runs.
  Alerts, marks and labelled clips stay, and nothing more goes on vacation. On a test
  deployment this frees about 15 GB of the street camera's 34 GB; that camera had lost
  117 clips in a morning with "nothing left to prune". When asked for a clip that is gone
  here (the 🎞 button, the other cameras, a video asked for in words), the bot reads it
  back from the archive, checks it, keeps it a day under `media/restored` and sends it.
  It says "getting it from the archive" while it waits, and says plainly when the
  archive's machine cannot be reached.
- **The archive runs before a folder is full**
  ([ADR-0039](docs/architecture/adr/0039-archive-before-the-folder-is-full.md),
  [docs/archive.md](docs/archive.md#before-a-folder-is-full)): `vidette serve` runs it
  early, any time of day, when a clip folder holds 80 % of its collector's `--max-size`,
  its disk has less than `--min-free` plus 5 GB free, or its collector lost a clip
  (`archive.early`). Runs are at most every 30 minutes, and never while another holds the
  lock. A run that finds the lock taken no longer overwrites the running one's state.
  Early runs copy first the clips the pruner takes next. After the copy they delete
  copies that nothing keeps, oldest first, down to 70 % of the cap (and the disk back to
  its floor plus twice the margin): never a clip without a verified copy, one something
  keeps, or one younger than `--prune-min-age`. Collectors write their limits to their
  state file for it. A failing archive is said once a day in Telegram, without a sound.
  `/status` marks early runs, `vidette archive check` shows what calls one, and
  `vidette archive sync --early` runs one by hand. On a test deployment the night run had
  copied 6.1 GB of a day of about 46 GB: the pruner had taken the rest. A folder full of
  clips something keeps (there: 25 of 30 GB near an alert) stays full: that is a decision
  about what keeps a clip, left open.
- **Fewer false alerts at the household's cars**
  ([ADR-0038](docs/architecture/adr/0038-our-car-needs-someone-at-it.md)): the
  household-vehicles rule no longer raises a verdict where the judge counted nobody (a cat
  on the roof, the car itself driving off: `vehicle_rule: nobody`), and
  `household_vehicles.trust` / `trust_hours` let the judge's own "walked past"
  (`passer_by`, `car_passing`) stand by day (`vehicle_rule: trusted`); after dark anyone
  not recognised at the car still wakes. An early window where the judge counted nobody
  no longer wakes anyone at once: the whole clip decides, seconds later. On a test
  deployment's 21.11 and 22.11, re-decided from the stored verdicts: 41 alerts → 22, not
  useful 36 → 19, both useful ones kept. An early alert the whole clip dismissed now ends
  the incident mode it alone started (ADR-0022's "keep everything" for 10 minutes), which
  ran about 3 hours a day there, driven by these same false alerts. The stretches a
  collector keeps only for incident mode (nothing moved) are no longer pre-filtered or
  judged, and a clip that moved goes first: on 22.11 they took 1 206 pre-filter runs while
  67 clips that moved were never looked at in time. A later alert that wakes anyone and
  joins an earlier one on the same camera now sends its own frame and clip under it.
- **Videos asked for in plain words: a longer window, named cameras, high quality**
  ([docs/other-cameras.md](docs/other-cameras.md#each-camera-as-it-recorded)): the
  assistant's `send_clips` takes `before`/`after` (seconds around the moment, at most 300
  each; the model is told the default window, so "10 seconds more" can be counted),
  `cameras` (by id or by the name the bot shows; an unknown one is answered with the list)
  and `quality: high`. With `quality: high` or named cameras the bot sends each camera's
  own recording, one video per clip, cut with a stream copy at the camera's resolution; a
  cut over Telegram's 49 MB is encoded again (H.264, at most 2560 pixels wide, the bitrate
  that fits) and its caption says so. A request with such details ("in high quality",
  "30 seconds before and after", "later") no longer gets the quick default mosaic: it goes
  to the model. On 21.11 "10 seconds more, in high quality" got the same 640-pixel mosaic
  three times, and "the whole video of that person" the event's own clip again.
- **Test mode in the bot** ([docs/telegram.md](docs/telegram.md#test-mode)): `/test`
  (`/тест`, a button for 60 minutes) makes the household count as strangers on every
  camera for 15 minutes, so a staged test (one of us trying the door, the gate or a car)
  wakes someone the way a stranger would, while `known_people: quiet`, `unless_known`
  levels and the household-vehicles rule keep everyday comings and goings quiet. Events
  that start in the window are judged with the household as faces matching nobody
  enrolled (no reference photos, no `known_people: quiet` rule) and routed the same way;
  faces too small to tell are unchanged. Their alerts say «🧪 Тестовый режим до 21:15»;
  their ratings are kept apart (no label, no example, no suggestion, no calibration mark,
  not in `/status` or `vidette eval alerts`). It ends by itself and the bot says so once;
  `/test stop` ends it early; the window survives a restart (database meta `test_mode`).
- **One person, one identity per clip** ([docs/people.md](docs/people.md#how-a-face-becomes-an-identity),
  [ADR-0034](docs/architecture/adr/0034-one-person-one-identity-per-clip.md)): the face
  check puts each face on the person the detector followed through the clip (the
  windows' 1-second track, or one made when faces need linking). A person recognised in
  any frame is that person in every frame, small and turned-away faces included; a
  person nobody recognised is one stranger however many faces they showed; a face on no
  track, or that two people's boxes could hold, is grouped as before, so an unreadable
  face is still never assumed to be someone enrolled. A face too small or blurred to be
  recognised again never starts an identity: unreadable faces start none (no more weak
  identities from live matching), readable ones only from
  `people.identities.start_min_face_px` (64). The alert's person line counts people in
  one short phrase («свои: Ada, Bob», «свой: Ada и 1 незнакомец (лицо мелкое)»,
  «3 незнакомца»), never a list, never more strangers than the judge counted beyond the
  people recognised. `vidette people identities tidy` removes, after a backup, the
  identities the new rules would not have started that nobody decided anything about.

- **Rings in RAM, an encrypted archive, vacation mode**
  ([ADR-0035](docs/architecture/adr/0035-rings-in-ram-an-encrypted-archive-and-vacation.md)).
  `vidette collect --ring-dir DIR` keeps a continuous camera's ring in `DIR/<camera>/`
  and cuts clips next to it, so the dataset's disk sees only kept clips; meant for a RAM
  disk (`deploy/macos/vidette-ramdisk.sh` with its launchd job `dev.vidette.ramdisk`, or
  a tmpfs). There `--ring-size` is the cap and `--ring-min-free` (64 MB) the floor; a
  missing ring dir is waited for (`--ring-wait`, 30 s), replaced by a ring in the dataset
  with a warning, and taken back when it appears. `managed_cameras.ring_dir` does the same
  for cameras added in the web app ([docs](docs/collect.md#the-ring-in-ram---ring-dir)).
  `vidette archive` and the server's `archive:` section copy each clip with its sidecar,
  key frames and face crops to an SSH host or a folder at night, encrypted here with
  [age](https://age-encryption.org) (on by default; the private key never leaves), at
  `bandwidth`, oldest first; a copy counts once its SHA-256 matches there. The target
  keeps `keep_days` (7) and `max_size`; `keep_local` (opt-in, default `forever`) deletes
  local clips with a verified copy that nothing else keeps; the collectors' pruner deletes
  copied clips first. `restore`, `list`, `check`, `keygen`, and `put` for imports that are
  read back and compared file by file before `--delete`. Vacation mode
  (`vidette archive vacation on`, the bot's `/vacation`) deletes nothing on either side
  and copies every hour; `/status` shows it and the archive's last run
  ([docs/archive.md](docs/archive.md)).
- **Useful or not, and what it teaches** ([docs/telegram.md](docs/telegram.md#the-buttons),
  [ADR-0033](docs/architecture/adr/0033-useful-or-not-and-what-it-teaches.md)): the buttons
  under an alert are 👍 useful / 👎 not useful; 👎 asks one quick follow-up (the
  description is wrong, right but not needed, ours, an animal, passers-by, other).
  Whether the verdict was right is still derived (useful and "right but not needed" are
  right; "no reason" is not known), so `vidette eval alerts` and `--opinions` keep their
  numbers and old ratings read as they were stored. A rated alert keeps one button,
  ↩️ correct. `/status` and `vidette eval alerts` show the useful rate by camera, scenario
  and time of day over 24 h and 7 d. Opt-in `understanding.preferences`: both judges hear
  a few of their own one-line descriptions of alerts rated useful or not needed per
  camera (no images, names or plates) and answer `owner_wants`; a "no" may only send an
  alert to the evening digest, never a critical scenario, a stranger at night or a raised
  level, and never raises anything. A policy's new `digest_only` rules send a scenario on
  some cameras and hours to the digest; when one scenario, camera and day or night has 8
  alerts rated not needed in 30 days and none useful, the bot proposes such a rule with
  Apply / Not needed, and only Apply writes it into the config file (backed up, validated, logged,
  with Undo).
- **The household's own vehicles** ([docs/configuration.md](docs/configuration.md#household-vehicles),
  [ADR-0032](docs/architecture/adr/0032-the-household-s-own-vehicles.md)):
  `understanding.household.vehicles` lists them (a description in the judge's words, an
  optional title, plate and reference photo, the cameras where each stands). On those
  cameras both judges are told them in one numbered line and answer `household_vehicle`:
  which one a person touches, opens, leans into, looks inside, sits on or hits. A policy's
  `household_vehicles: {stranger, household}` turns that into a scenario by who it was:
  anyone the local face check did not recognise as enrolled (an unreadable face included)
  is raised to `stranger`, the recognised household is lowered to `household`; other cars
  stay as before. The alert says "🚗 Our vehicle: … · the person is not recognised as one of
  us"; the verdict keeps the vehicle, how the rule read the person and what the judge
  named. A plate goes to a local model; plates and the reference photos (384 px, after the
  household's faces in the labelled block before the scene) go to a cloud judge only with
  `share_identities`. `vidette validate` says what goes and when the rule has nothing to
  work on; `vidette eval alerts` replays it.
- **Labelling one clip at a time in the bot** ([docs/label.md](docs/label.md#in-telegram-one-clip-at-a-time)):
  `/label` (or `/разметка`) sends the drafts waiting for review one message each: a
  video of at most 15 s around the moment (H.264, short side at most 720 px, no sound,
  upright), "3 of 10", the model's guess in one line, and buttons ok / alert / courier /
  ours / animal / other ("other" asks for a few words: a scenario's name, "don't know",
  or a note on `other`). The answer is a reviewed label written by the same code as a
  contact sheet's reply; the message becomes "✓ courier" without buttons, so a second
  tap does nothing, and the next clip follows. The session survives a restart; `vidette
  telegram label` starts one from the command line. Optional daily offer
  (`notifications.telegram.review.offer`, `offer_at` limited to 09:00 to 22:00). Settings
  under `notifications.telegram.review`.
- **Correcting an answer in the bot** ([docs/label.md](docs/label.md#correcting-an-answer)):
  an answered review clip keeps "✓ courier" and one button, "↩️ correct", which brings
  back the six answer buttons for that clip. The next tap overwrites the label with the
  same edit as `vidette label apply DIR "N word"`, once (a double tap writes nothing more),
  without sending the next clip or moving the session. It works for 48 hours after the
  message's last answer; the open corrections are kept in the database, so a restart keeps
  them.
- **The camera behind each clip** ([docs/label.md](docs/label.md#cameras-what-recorded-each-clip)):
  `devices:` in a dataset's `labels.yaml` declares per camera which hardware recorded it
  and since when (`vendor`, `model`, `quality`, `since`, `until`, `replaced`); every entry
  gets its device and picture quality (`weak` for cameras behind a Eufy base station,
  `good` when declared, else `unknown`) by camera and time. Nothing is deleted: clips of
  replaced cameras stay as the "weak camera" case and are not offered for review.
  `vidette label devices` shows and records swaps, `vidette label queue` shows what
  `/label` would offer, and `vidette eval` / `vidette eval alerts` take `--quality` and
  `--device`.
- **Two judges, and who decides** ([docs/cloud-judge.md](docs/cloud-judge.md#modes-and-who-decides),
  [ADR-0027](docs/architecture/adr/0027-two-judges-who-decides.md)):
  `understanding.judge.mode` `local` | `cloud` | `compare` and `decides` `either` |
  `cloud` | `local` replace `cloud_for` and `escalate` (rejected with the replacement).
  In `compare` both judge every clip with a person: the cloud's verdict counts at once,
  the local model's follows as a second opinion on a queue of its own (same frames, same
  slot and pace, never waited for); with `decides: either` an alert from either goes out,
  late when it is the local model's. Both opinions are kept on the event; the alert shows
  them in one line (`Claude: passer-by · local: at the door`) and is edited when the
  second arrives; /status shows the last day's and week's agreement and whose call the
  household's marks agreed with; `vidette eval alerts --opinions` scores either / cloud
  decides / local decides on the rated alerts without calling a model.
- **A cloud judge for the clips with people** ([docs/cloud-judge.md](docs/cloud-judge.md),
  [ADR-0026](docs/architecture/adr/0026-cloud-judge-for-candidates.md)): with
  `understanding.judge.mode: cloud` the local model stays the judge, and the
  clips the pre-filter judges first for a person go to `understanding.vlm.cloud` instead;
  a local alert on any other clip is checked by the cloud first. When the
  cloud gives no answer (no key, no network, a timeout, its budget spent) the local model
  judges and the log, the verdict (`route`) and /status say so; nothing is left unjudged
  for it. Off by default; not yet measured on real footage with a real key.
- **Opt-in: the cloud judge may know the household**
  ([ADR-0029](docs/architecture/adr/0029-cloud-judge-may-know-the-household.md)):
  `understanding.vlm.cloud.share_identities` (off by default) tells the cloud judge the
  enrolled people's names and shows it up to `reference_faces` (2) of their enrolled face
  crops each, 6 in all, after the clip's frames; never a stranger's identity, an embedding
  or a whole photo. `vidette validate` says what goes; the eval's fingerprint includes it.
- **Claude as a cloud backend**: `understanding.vlm.cloud.preset: anthropic`, through
  Anthropic's SDK (the optional extra `vidette[anthropic]`), default model
  `claude-haiku-5-5`. Structured outputs for the verdict, the policy marked for the prompt
  cache, `effort` (default `low`), SDK retries (`max_retries`), the key read from
  `api_key_file` or `$ANTHROPIC_API_KEY` when a call is made (a missing key is a fallback,
  not a failed start). Every call is logged with its tokens, cache hits, images and cost;
  the bot's /status shows the day's cloud calls and spend; new `max_usd_per_day` is a hard
  stop for any cloud backend; prices gain `usd_per_mtok_cache_read` / `_cache_write`.
  A cloud judge still never hears a name and is sent only the clip's frames (tested).
- **A daily cap that asks** ([docs/cloud-judge.md](docs/cloud-judge.md#when-the-days-cap-is-reached),
  [ADR-0028](docs/architecture/adr/0028-a-daily-cap-that-asks.md)): with
  `understanding.vlm.cloud.on_budget: ask` reaching `max_usd_per_day` no longer stops the
  cloud; the Telegram bot asks the owner once that day, keep going or switch the paid
  model off, and it stops by itself at three times the cap. Switched off, the local model
  judges every clip until someone switches it on again with the bot's button; the switch
  survives restarts and /status shows it. Default `stop`, as before; without the bot,
  `ask` works as `stop`.
- **`vidette eval alerts --cloud-judge MODEL`**: replays the rated alerts with that
  routing; the report says who judged each verdict and what the priced calls cost.
- **`vidette camera setup-reolink`** ([docs/camera-ai.md](docs/camera-ai.md#setting-up-a-new-reolink-camera)):
  one command for a new Reolink camera: reads model, firmware and streams, turns on RTSP
  and ONVIF, sweeps the focus for a region and keeps the sharpest position (autofocus
  off), writes the main and sub stream URL files (chmod 600) and prints a disk-aware
  collector command and the serve.yaml snippet. `--dry-run` only reads.
- **`vidette collect --continuous --detect-url-file`** ([docs/collect.md](docs/collect.md)):
  the motion gate reads a second stream of the same camera (its sub-stream) and the main
  stream is only copied into the ring, never decoded. A 4K camera's collector went from
  about 10 % to 4.5 % of one core on a test Mac.
- **The cameras' own detectors as evidence** ([docs/camera-ai.md](docs/camera-ai.md),
  [ADR-0024](docs/architecture/adr/0024-camera-onboard-ai-as-evidence.md)): cameras listed
  under `understanding.camera_ai.cameras` (Reolink HTTP API for now; credentials from a
  file) are asked every second what their onboard detector sees, and each clip keeps
  what it said (`intent.camera_ai`). With `onboard_ai: true` (off by default) the
  pre-filter judges first a clip in which the camera saw a person, and does not judge one
  in which it saw only an animal while its own detector found nobody.
- **`vidette eval alerts`** ([docs/eval.md](docs/eval.md#replaying-the-alerts-the-household-rated)):
  the alerts the household rated in Telegram become a set (`~/vidette-data/eval-alerts`,
  no chat ids), each clip is replayed through today's pipeline (pre-filter, windows, face
  check, judge, routing) with the service's own worker on a throw-away database, and the
  report says how many wrong alerts would still fire, how many right ones would, the
  precision and a per-reason table. Replays are cached per pipeline fingerprint;
  `--set KEY=VALUE` measures a variant without editing the config.
- **Cameras in the web app** (branch `product-polish`,
  [docs/cameras-in-the-app.md](docs/cameras-in-the-app.md),
  [ADR-0025](docs/architecture/adr/0025-cameras-managed-from-the-web-app.md)). A Cameras
  page adds a camera in three steps: find it on the home network (a port check of the
  private /24, one ONVIF question, a never-touch list in `managed_cameras.discovery.exclude`),
  test the login with a live picture and plain reasons when it fails, name it. The server
  then runs one `vidette collect` per camera, restarts it with backoff and stops it
  cleanly; the camera's folder joins the clip folders without a restart. The RTSP URL is
  kept in one private file, never in the database or an API answer. New config section
  `managed_cameras`. Tested against the fake RTSP camera; not run on a real one; needs
  ffmpeg, which the Docker image does not have.
- **Camera health** on the same page for every camera (added in the app, a clip folder, or
  listed under Frigate): state, newest picture, last clip, clips in 24 h, picture size and
  frame rate, disk use, the model's time per clip, and problems as codes the app turns
  into one sentence and one thing to do. `GET /api/v1/cameras`.
- **Setup checklist** (`GET /api/v1/setup`): what a new install still needs, shown on the
  Events page until done and on the System page, with "who gets the alerts" in plain words.
- **The web app speaks English and Russian** for navigation, Cameras, the checklist and
  the Events page's frame (`web/src/i18n.ts`); the language follows the bot's, else the
  browser's, and a switch in the header.
- **Incidents across cameras** ([docs/incidents.md](docs/incidents.md),
  [ADR-0022](docs/architecture/adr/0022-incidents-across-cameras.md)). When an alert goes
  out, the other cameras' events with a person within `incident.link_within` (3 min) are
  linked: the same face; else, with the opt-in `incident.look`, similar clothing colours
  on neighbouring cameras ("probably the same person"; never stored, never a reason to
  alert); else only "at the same time". The alert gets one `🔗` line per link and the same
  person's best frame and clip; the links are kept on both events (`intent.incident`),
  returned by the events API, shown on the web app's event card and in the evening
  digest; a linked event the judge had dismissed is marked `reopened`. **Incident mode**:
  for `incident.keep_for` (10 min) after an alert, every collector keeps everything it
  sees, the pre-filter skips nothing and the judge is told about the alert.
- **Long clips are judged around the person** (`understanding.windows`): a clip longer
  than 30 s in which the pre-filter saw a person gets a detector track (a frame a second)
  and up to three windows of at most 20 s, the one with the last sighting first, small or
  far people enlarged, next to the frames it was always judged on; a window that wakes
  for anyone decides. On a test deployment an 81 s clip judged ordinary on four activity
  frames became a critical alert.
- **`vidette collect`: woken streams are evidence.** With `--base-station`, a woken stream
  the motion gate cut nothing out of is kept whole (trigger `wake`), short wakes down to
  `--wake-min` (0.5 s); after a woken stream the next look comes after `--base-reconnect`
  (1 s), asleep checks every 2 s; ring segments younger than `--ring-min-age` (30 min)
  survive `--ring-size`; `--incident-file` (found through `--serve-config`) for incident
  mode. On a test deployment 130 to 220 woken streams a day had been dropped on one camera.
- **A pre-filter before the live judge** ([docs/prefilter.md](docs/prefilter.md),
  [ADR-0021](docs/architecture/adr/0021-pre-filter-before-the-judge.md)), opt-in
  (`understanding.triage`): every clip-folder clip is looked at on the machine that runs
  `vidette serve` before it waits for the model. An object detector (YOLOX-S, Apache-2.0,
  from the OpenCV model zoo, pinned by sha256, through OpenCV DNN from the `vidette[people]`
  extra; `vidette triage models` downloads it, `serve` never does) runs on up to 8 frames
  where the picture changed and the collector's key frames (and a frame every 4 s on long
  clips where nothing changed); the clip's activity map and the motion gate's facts say
  how much changed and whether it was light. **now**: a person, a weaker person
  candidate, a moving vehicle, anything not checked, judged first with people ahead of
  vehicles; **later**: an animal or motion with nobody seen, judged only while the
  model's slot is idle, for 10 minutes; **skip**: nobody found and only a light change,
  tiny motion or the camera's usual movement (learned per camera from empty clips;
  person-like shapes that are always there are learned too and stop counting, never to a
  skip), or
  an early window with nobody yet; never judged, the event keeps "not judged: …". Nothing
  is skipped without a detector check; an early window with someone makes its whole clip
  *now*, and so does a lamp switching on while things move. The decision is kept on the
  event (`intent.triage`); deep analysis ranks the
  clips the judge never reached by it and leaves skipped ones out, and waits only for
  *now* clips. `/status` counts the classes. Replayed over a test deployment's 14 to 17
  November (about 2,000 clips a day): 46 to 49 % *now*, 20 to 29 % *later*, 23 to 31 %
  skipped; of the alerts, reviewed labels, waking verdicts and readable faces known, none
  skipped; clips with a person reached by the judge 93 to 98 % of the time in a
  simulation of its queue, against 40 to 50 % before ([measured](docs/prefilter.md#measured-on-a-test-deployment)).
- **`vidette triage models | check | replay`**: the model; what the pre-filter would do
  with clips; the pre-filter over a service's stored events (read-only, no model call,
  observations cached): classes per day, what it would have skipped of everything known
  (alerts, marks, reviewed labels, faces, people the judges counted, each listed), and a
  simulation of the live queue next to what the service really judged.
  `vidette eval --judge triage | triage-now` scores a labelled set: recall is the share of
  alerts the pre-filter lets through. `vidette policy dry-run` counts what it skipped.
- **`vidette policy dry-run`** ([docs/calibration.md](docs/calibration.md#dry-run-what-a-policy-would-have-done)):
  the last N days of stored verdicts, from Frigate and clip folders alike, routed again
  through the config's policy or a proposed one (`--policy-file`) and calibration
  (`--calibration replay`: from the marks in the order they were given; `active`: the
  steps in force now; `off`), per day (events, would wake, as written, digest, silent,
  unjudged, really sent, marked 👎/👍) and per scenario and camera, with the steps the
  replay made. The database is opened read-only; nothing is sent and no model is called.
  `--verdicts live | deep | best`, `--json`.
- **`vidette eval` on stored verdicts** ([docs/eval.md](docs/eval.md#scoring-what-the-service-already-said)):
  `--judge stored-live | stored-deep | stored-best` score what a running service already
  said, read-only from its database (`--db`, default the config's), matched by clip path,
  abstaining with "not in the database" or "not judged"; `--policy-from-config NAME` takes
  a service's policy with levels as ground truth (its alerting scenarios); several
  datasets are scored as one (`vidette eval A B C`, ids prefixed with the set's name);
  the report adds false alarms and misses per day (text and JSON). First numbers on a
  test deployment in docs/eval.md.
- **Calibration from 👍/👎** ([docs/calibration.md](docs/calibration.md),
  [ADR-0020](docs/architecture/adr/0020-calibration-from-marks.md)): per scenario of a
  policy and per camera, after 4 counted 👎 and no 👍 within 14 days, one step quieter:
  first the alert wakes only when the judge is at least 90 % sure, then it goes to the
  evening digest only (still confirmed, listed as "in the digest by your marks"). "The
  recording froze", "Wrong camera" and "One of us" do not count; mostly "Right, but not
  important" skips the bar. A 👍 on an alert a step kept in the digest takes it back at
  once. Scenarios of a `wake: always` level (and `calibration.protect`) never go to the
  digest and get a bar of at most 75 %. Steps are stored in a new `calibration` table with
  their evidence (schema v7), never in the config; the bot says each one in one silent
  line with an Undo button, `/tuning` lists them, the System page has a Calibration card
  (`GET /api/v1/calibration`, `POST /api/v1/calibration/{id}/revert`), and `vidette policy
  calibration [undo ID]` works from the command line. 👍/👎 from the web page now also
  record a review and trigger calibration. Config: `calibration:` (on by default).
- **The bot in English** (`notifications.telegram.language: en | ru`, default `en`): every
  message, button, toast, prompt, the digest, `/help` and the assistant's quick answers
  come from one catalog per language (`vidette.telegram.i18n`, English the reference,
  Russian a full translation); a test keeps the catalogs complete with the same
  placeholders and fails on a Cyrillic phrase outside them. Free text from models (the
  judge's description, deep analysis, the assistant) follows the same language through
  the prompt unless `understanding.vlm.language` is set. Questions are understood in
  English and Russian whatever the setting. The assistant's tool results are plain
  English for the model.
- **Deep analysis** ([docs/deep.md](docs/deep.md),
  [ADR-0019](docs/architecture/adr/0019-deep-analysis.md)): `understanding.deep` gives the
  day's clips with people, faces or vehicles (and those the live judge never reached) a
  second look by the judge's model: one request with up to eight frames and no policy
  that describes what happens, then a text-only request that decides under the policy
  from that description, in the owner's language. The result is stored next to the live
  verdict (`events.deep`), compared with it (agree, disputed, uncertain, only deep);
  disputed and uncertain clips become `status: draft` entries in their dataset with both
  verdicts in `notes`. A persistent queue (`deep_jobs`) with priorities, retries, a
  night window (01:00-07:00); it uses every moment the slot is free, and outside the
  window takes a turn of its own after `trickle_every` without a finished clip; no daily
  cap unless `max_clips_per_day` is set. One model slot per server for the whole process
  (`vidette.vlm.gate`): the live judge and the assistant go first and take the slot back
  from a deep request; before each request the server's
  `/slots` must show an idle slot, else it backs off. The evening digest quotes deep
  descriptions and lists what only the deep look flagged. `vidette deep status | show`.
- **Identity merge pass** ([ADR-0018](docs/architecture/adr/0018-identity-merge-pass.md),
  [docs/people.md](docs/people.md#the-merge-pass-one-person-found-later)): identities that
  are certainly one person are joined after the fact: the same moment on one camera
  (faces 0.85 alike within 10 minutes) or clear faces that match like a live join with
  no closer rival. Complete linkage; never across one clip, a person's split or undo, two
  marked identities, a known person, or the household/stranger line. Audited (`merges`),
  reversible (`--unmerge`, `--undo RUN`, sightings kept apart afterwards), a backup
  before every pass that merges; old numbers resolve to the identity they went into.
  `vidette people merge` (dry run by default) prints the score distribution behind the
  thresholds; `vidette serve` runs it after new sightings (`people.identities.merge`).
- **Quieter alerts that can be argued with**
  ([ADR-0017](docs/architecture/adr/0017-subject-frames-other-cameras-and-questions.md)):
  an alert's album holds only frames that show its subject (the best moment of each face,
  then the frames the judge says show what its verdict is about; at most `frames`, now
  3), not four evenly spread frames of an empty street. The judge names those frames
  (`subject_frames`), and a scenario that alerts with no frame showing it is an
  abstention, not an alert. The prompt says that ordinary use (getting into a car,
  unlocking a door) is not an attempt, that an alerting scenario needs the act in the
  frames, and to describe what people do rather than a guessed gender, age or
  ethnicity. 👎 offers reasons (passed by, own car, ours, animal, vehicle, light, stalled
  recording, wrong camera, right but not worth it, other with a typed answer), kept on the
  event (`intent.review`) and as the dataset entry's new `reason`; after any answer the
  buttons shrink to one that says what was chosen, and tapping it takes the answer back
  exactly (feedback, label, face decision).
- **The other cameras at the moment of an event**
  ([docs/other-cameras.md](docs/other-cameras.md)): every clip-folder clip overlapping
  15 s before to 45 s after the moment a person was first seen, on every camera, found on
  demand; "the same person" only when an identity or an enrolled person is in both face
  reports; `cross_camera.lag_up_to` for cameras whose video arrives late (measured 0 to
  100 s for a battery camera behind a base station, 0 to 4.5 s for cameras that stream all
  the time), their times marked approximate. One mosaic video in real time (landscape
  cameras stacked, a portrait camera beside them, grey where a camera recorded nothing),
  ffmpeg only, split under the size limit. Web event card, «📹 Другие камеры» under an
  alert, `GET /api/v1/events/{id}/linked` and `…/linked.mp4`.
- **Questions in plain words, and MCP** ([docs/assistant.md](docs/assistant.md)): free
  text from an allowed chat (a reply to an alert makes it the context) goes to a small
  tool-calling assistant: find events, an event's details, the clips at a moment, where an
  identity was seen, send the mosaic, mark an event, today's digest. The judge's local
  endpoint by default (native tool calls, a JSON-action prompt for servers without them),
  `assistant.backend: cloud` opt-in and never given a name, a face or a frame. The three
  commonest questions skip the model. The read-only tools at `POST /api/v1/mcp` behind the
  API's auth.
- **Anonymous identities** ([docs/people.md](docs/people.md#strangers-who-come-back),
  [ADR-0014](docs/architecture/adr/0014-anonymous-identities.md)), opt-in
  `people.track_unknown` (off by default): a readable unknown face of at least 64 px that
  is not close to anyone enrolled joins the identity it matches (SFace cosine ≥ 0.50 and
  0.06 clear of any other) or starts "stranger #N"; never named unless someone types a
  name. The judge's face line says how often and where ("this is the 3rd time today;
  cameras in the last hour: …"), counts only for a cloud judge; `recurrence:` on a policy
  with levels raises a lower scenario to `raise_to` after N sightings within a window or
  on several cameras within minutes, and on any sighting of an identity marked
  suspicious. Telegram: «незнакомец №12, 3-й раз за сегодня»; "Это свой" and "This is …"
  promote the identity to a known person. Web: People → Identities with every sighting
  and its clip; rename, mark suspicious or familiar, merge, split, promote, delete. One
  SQLite file and one crop per sighting in `~/vidette-data/identities` (0700/0600,
  refused in a git tree, `secure_delete`), 30-day retention for unnamed, unflagged
  identities; `vidette people identities list | backfill | expire | delete`. No
  appearance attribute anywhere.
- **Every face, its best moment, answers that can be taken back**
  ([ADR-0016](docs/architecture/adr/0016-every-face-reversible-decisions.md)): with
  `track_unknown`, everyone whose face is found gets an identity (readable faces from
  40 px join or start one; faces too small to compare start a weak one, merged by hand;
  a face close to someone enrolled gets one marked so, and never raises a level). A
  second look around every face (6 frames a second, at most 24 more frames) keeps the
  sharpest, most frontal moment as the crop and embedding: on ten clips with faces, 142
  readable faces instead of 40 and a sharper crop in 8 of 10. Every answer about a face
  records what it changed and can be changed or taken back (web: Change, Undo,
  Familiar…, New identity…, Add to…; Telegram: «Кто это?» with Свой, Знакомый, Новый
  знакомый…, Новая личность…, Чужой, Отменить решение, a name by reply). "Familiar"
  (formerly "ignored") counts like the household for `unless_known` and `known_people:
  quiet`; the critical list still wakes. Identities: likely duplicates with one-tap
  merge, bulk merge, moving one sighting, taking a promotion back.
- **Telegram bot** ([docs/telegram.md](docs/telegram.md),
  [ADR-0013](docs/architecture/adr/0013-telegram-bot.md)): `notifications.telegram` in
  `vidette serve`, long polling only (no webhook, no open port). An alert is an album of
  key frames and the clip (≤ 20 MB, else a link) plus a text with the camera, time, the
  judge's description and who the face check recognized, in the chat's alerts topic, once
  per event and chat; one camera's alerts within 5 minutes edit the first message.
  Buttons 👍 / 👎 / "Это свой" / "Не знаю" record the event's feedback, a reviewed label in
  the clip's dataset (`labels.yaml`, through the `vidette label apply` code) and, for
  "Это свой", a face confirmation. An hourly silent digest of everything that did not
  wake anyone, with the reason for events without a verdict; `/status`, `/live` (says
  live view will be part of the Vidette app), `/quiet`. Only allowed chats get any
  answer; `recipients: first` for a trial; `names` off by default. `vidette telegram check | try CLIP` checks the setup and
  sends one real clip as a test alert. launchd template
  [deploy/macos/dev.vidette.serve.plist](deploy/macos/dev.vidette.serve.plist).
- **Policy levels**: `policies[].levels` (highest first), each with scenarios and a `wake`
  rule (`always`, `unless_quiet`, `unless_known`, `never`). The judge names one scenario
  (an `enum` in the JSON schema) and how many people it saw; the level decides whether the
  event is an alert and who wakes. `understanding.vlm.language` for the description.
- **`vidette serve --env-file`**: `KEY=VALUE` files for `${VAR}`s, read as plain
  assignments (not shell), never printed; a file readable by others is reported.
- **Known people** ([docs/people.md](docs/people.md),
  [ADR-0012](docs/architecture/adr/0012-known-people.md)): opt-in local face recognition
  for enrolled people (`pip install 'vidette[people]'`; YuNet MIT + SFace Apache-2.0 from
  the OpenCV model zoo, pinned commit, sha256-checked, downloaded only by the CLI). A face
  check over each clip's frames gives the judge one line of facts (names for a local model
  only), counts unreadable faces as "no clear face", never as strangers, and is stored with
  the clip or event. `known_people: quiet` on a policy; `vidette people models | add |
  list | match | scan | confirm | sheet | remove`; `vidette label draft --people` and
  contact-sheet replies `5 Sam` / `5.2 stranger`; `vidette eval --people
  --known-people`; a People page and confirm buttons on event cards. The people folder is
  refused inside a git work tree and kept 0700/0600.
- **Repository privacy checks**: `.github/scripts/privacy_check.py` (credentials in camera
  URLs, private addresses outside documentation ranges, images or video outside the
  folders allowed to hold them and never under `faces/` or `people/`, personal e-mail
  addresses) and gitleaks with a pinned, checksum-verified binary, in CI; the same as a
  local hook (`make hooks` or `.pre-commit-config.yaml`). `.gitignore` covers datasets,
  face crops, model weights and camera URL files.
- **Frigate source**: review items, tracked objects and availability over MQTT, parsed
  leniently into source-agnostic incidents; camera and severity filters; reconnect backoff;
  malformed payloads counted and reported. Read-only HTTP client for review items,
  snapshots, recording frames and clips. Built against the payloads documented for Frigate
  0.18; reviews need 0.14 or newer.
- **Events from Frigate**: one `observed` event per review item with a cached snapshot, a
  clip fetched on request, and Frigate's own severity and GenAI summary. `observed` never
  notifies.
- **`vidette eval`**: labelled dataset format, judge interface, four model-free baselines,
  precision and recall with 95 % Wilson intervals, false alarms per day, VLM cost
  projection, `--scaffold` for folders of exported clips, text and JSON reports. A
  five-entry synthetic sample in `datasets/`.
- **`vidette frigate check | tail --record | replay`.**
- **`vidette collect`** ([docs/collect.md](docs/collect.md)): waits for a battery camera's
  RTSP stream (Eufy NAS RTSP) and keeps each wake period as a dataset clip with 4 to 8 key
  frames and a JSON sidecar. TCP port check while the camera sleeps, one client, clean
  TEARDOWN on every stop, backoff on 404 and silent sessions; hard cap on the folder
  (default 5 GB) and a free-space floor (default 10 GB); credentials only from the
  environment or `~/.config/vidette/rtsp-url`, scrubbed from every line it prints;
  launchd template for macOS.
- **VLM judge** ([docs/vlm.md](docs/vlm.md)): one OpenAI-compatible client, two
  backends the user chooses between: `local` (Ollama by default) and `cloud` (presets for
  OpenAI, Gemini's OpenAI-compatible endpoint, OpenRouter, or any custom URL). Frames
  spread over the clip and shrunk to 768 px, JSON-schema answers (with fallbacks for
  servers that lack them), `unsure` as an abstention, a hard daily call budget, a
  per-minute pace, timeouts, and latency, tokens and cost (from prices you configure, never
  defaulted) on every verdict.
- **`vidette eval --judge vlm-local --judge vlm-cloud`** compares judges side by side with
  a measured cost and latency table and abstentions by reason; VLM judges run only when
  named. Machine-drafted labels (`status: draft`) are excluded from scores until reviewed
  (`--include-drafts` scores them, loudly).
- **`vidette label`** ([docs/label.md](docs/label.md)): `draft` gives every new clip a
  numbered entry with the model's proposal (scenario from the set's vocabulary,
  alert/silent under the first policy, one line, confidence) and draws PNG contact sheets
  (8 to 12 clips, large numbers, four key frames each, pure Python, no imaging library);
  `apply` takes a reply such as `3 courier, 7 alert, rest ok` (Russian too), refuses
  anything ambiguous as a whole, and rewrites only the blocks it numbered; hand-written
  parts of `labels.yaml` stay byte for byte. `observed_hours` follows the collector's
  watched time.
- **Verdict worker**: each closed incident on a camera with a policy is judged by the
  selected VLM backend; an alert verdict (above the policy's sensitivity floor) moves the
  event to `confirmed` and notifies, a silent one to `dismissed`; abstentions leave it
  `observed` with the reason. Only incidents that ended in the last 15 minutes are judged,
  never the same event twice.
- **System page: Verdicts card** with an Off / Local / Cloud switch (stored in the
  database, wins over the config), the model, endpoint and where frames go for each, the
  day's calls against the budget, and a confirmation before switching to Cloud.
  `GET/PUT /api/v1/settings/vlm`. Clip folders show on the System page.
- **Clip folders as an incident source** ([ADR-0010](docs/architecture/adr/0010-clip-folders.md),
  [docs/clip-folders.md](docs/clip-folders.md)): `clip_folders:` turns each new clip in a
  folder into an incident and an event with a snapshot and in-place clip playback, so the
  pipeline runs without Frigate.
- **`vidette collect --continuous`** ([docs/collect.md](docs/collect.md#continuous-mode),
  [ADR-0011](docs/architecture/adr/0011-continuous-collect.md)): for a camera that streams
  all the time (or for every wake period of one that does not). One ffmpeg and one RTSP
  session feed a ring of 60 s stream-copied segments (default 3 GB, 24 h) and a motion
  gate (4 fps, 256×144 grey frame differences counted in pure Python, VideoToolbox decode
  on a Mac: about 5 % of a core for 1080p at 15 fps). Each motion event becomes a clip
  with 3 s of pre-roll and post-roll, cut from the ring by stream copy and finalized like a
  wake-period clip (MP4, key frames, sidecar with the gate's numbers), so `vidette label`
  and clip folders read it unchanged. The date/time overlay is masked by default;
  `--mask` adds regions. Disk priority: free-space floor, then clips, then the ring, which
  yields first.
- **`vidette collect --rotate 90|180|270`**: key frames turned upright for a camera on its
  side, the MP4 tagged with display rotation, pixels untouched.
- **`vidette collect --base-station`**: behind a base station such as a Eufy HomeBase a 404
  means the camera is asleep (the base station answers quickly and does not wake the camera), so it
  is checked every 5 s instead of backing off to 5 minutes. Opt-in; the default is
  unchanged.
- **Stream health per clip** ([docs/collect.md](docs/collect.md#stream-health)): the
  sidecar's `health` block, from packet times alone (no decoding, about 0.1 s a clip):
  frames, pauses over 0.5 s and the time they cover, the longest one, frames that came in
  a heap after a pause, the longest pauses as `[start, end]`. A pause of 2 s or more, or
  pauses covering a tenth of the clip, mark it interrupted.
- **Frames where the picture changed, with their times**
  ([docs/vlm.md](docs/vlm.md#what-the-judge-sees-and-answers)): from a clip, the judge
  gets real frames picked by packet, two per episode of change (found on 64×36 grey
  thumbnails of the key frames, no full decode), each frame's time in the recording, and
  every stall between two frames from the clip's stream health; the system prompt says a
  person who changes place is walking and that how long someone stayed is read only from
  frames without a stall between them. Frames are chosen once per event for all policies,
  kept under `media_dir/judge-frames/`, and become the Telegram album. Levels answers carry
  `first_person_frame` (`person_at_s`). The bot says «запись прерывалась» in the alert and
  the digest when the recording paused.
- **Early alerts** ([docs/telegram.md](docs/telegram.md#early-alerts-before-the-clip-ends)):
  `vidette collect --early 8s` copies the first seconds of a wake-period recording, or of
  a continuous mode's motion event, to `.early/` while it goes on (half-second Matroska
  clusters, flushed at once, make the part file and the open ring segment readable);
  the clip folder source publishes it within a second as a partial incident of the clip
  to come; an early alert goes out at once and the whole clip, judged under the same
  event, edits that message (the clip replaces the album's last item, the verdict is
  updated, a higher level buzzes once more, "not an alert after all" says so). An early
  "nothing" never hides a later alert.
- **Where the time went**: every event keeps `intent.timeline` (camera woke or motion,
  first frame, person seen, early window, clip closed and picked up, judge queued, started,
  finished) and an alert its `sent_at`; `/status` shows the stages of the last alert.
- The VLM judge sends a prompt the server refused for its context size once more with
  the same frames 20 % smaller.
- **`vidette collect --prune-oldest`**
  ([docs/collect.md](docs/collect.md#pruning-the-oldest-clips---prune-oldest)): a folder
  past 95 % of `--max-size` loses its oldest clips, each with its sidecar, key frames,
  face crops and early window, until it is under 90 %, instead of stopping the camera.
  Never pruned: labelled entries (any status), events of `vidette serve` that alerted or
  were marked (read-only from its database, via `--serve-config`), clips on any camera
  from 1 min before to 3 min after such an event, clips with face sightings or face
  decisions, and clips younger than `--prune-min-age` (24 h). Anything unreadable means
  no prune and the old stop, with the reason in the log. Off by default.
- **launchd template for a second camera**:
  [deploy/macos/dev.vidette.collect.camera2.plist](deploy/macos/dev.vidette.collect.camera2.plist).
- `server/uv.lock`; CI installs from it (`--locked`).

### Changed
- **A candidate's verdict waits for nothing it does not need**
  ([ADR-0036](docs/architecture/adr/0036-a-candidate-waits-for-nothing-it-does-not-need.md)).
  On a test deployment the cloud's verdict on a clip with a person came 67 s (median) and
  190 s (90th percentile) after the motion started, 20 and 118 s of it waiting for one
  judge loop that also ran the local model's 40 to 60 s calls on other clips. With two
  judges the worker now has two lanes: candidates never wait behind a local verdict; one
  event is never judged in both; the face check takes one clip at a time, the cloud
  lane's first; a long clip's windows go to a cloud model side by side, decided in the
  same order. Clips are decoded by the machine's video decoder (VideoToolbox on macOS,
  `VIDETTE_HWACCEL` for another or `none`; a failure runs again on the CPU), frames are
  extracted four at a time, and the judge reuses what the pre-filter read of the clip.
  Replayed on eight 4K H.265 and 1080p clips: the pre-filter's look 6.1 → 2.9 s, the
  judge's frames 2.7 → 0.5 s, the face check 7.0 → 3.7 s, a 34-s clip's person track
  10.7 → 7.2 s (medians). Simulated on ten hours of the deployment's arrivals: 32 s
  (median) and 74 s (90th percentile), of which 19 and 39 s are the clip still recording;
  early windows 37 → 22 s. The timeline adds `prefilter_started`/`_finished`,
  `judge_prepared` and `judge_answered`; an early window keeps its own queue time.
- The buttons under an alert ask "useful / not useful" instead of "right / false
  alarm", and "not sure" is gone; the reasons under 👎 are six, in a fixed order (the
  older ones still read). The digest counts useful and not useful ratings. The web app's
  👍/👎 were already "useful / not useful" and now store that.
- **`known_people: quiet` works at every level** ([ADR-0037](docs/architecture/adr/0037-only-the-household-in-view.md),
  [docs/configuration.md](docs/configuration.md#policies)). It used to be a sentence for
  the judge of a policy without levels and did nothing on a policy with levels, so two of
  the household at their own gate, judged `door_or_gate_attempt`, woke the owner at the
  critical level. Now it is a rule after the judge: when the face check is sure that
  everyone present is someone enrolled, an alert of the policy, critical included, goes to
  the evening digest («пытается открыть, свои: Ada, Bob (тревога не нужна)»), kept as
  `intent.lowered` (`by: household`, with the scenario and level it had). Sure means
  nobody else's face (a stranger, a face nobody can read off a recognised person's track,
  a familiar neighbour), the judge counting at least one person and no more than were
  recognised, every person track carrying a recognised face, and every recognition at
  least 0.10 above that person's threshold (0.50 by default; from the deployment's
  scores: readable faces matching nobody run right up to 0.40, and 0.27 % of pairs of
  different identities reach 0.50). Never in test mode, never for a level the
  recurrence or household-vehicles rule raised, never for a scenario or level in
  `understanding.preferences.protect` or `calibration.protect`; `intent.lowered.kept` says
  what kept an alert waking. An early window the rule would quiet waits for the whole
  clip. The face check's report keeps the threshold each recognition cleared;
  `vidette eval alerts` routes with the rule. The clip that started it still wakes with its
  live verdict: its recognitions are 0.41 and 0.409, and three of its five
  person tracks carry no face. Budgets: none touched (one parse of the stored report per
  alert of a quiet policy).
- **Pruning: a new clip beats an old one nobody needs** ([ADR-0031](docs/architecture/adr/0031-a-new-clip-beats-an-old-one-nobody-needs.md),
  [docs/collect.md](docs/collect.md#pruning-the-oldest-clips---prune-oldest)). A 4K
  street camera (about 0.55 GB of clips an hour) filled its 15 GB folder with clips under
  24 h and clips with faces, and dropped 182 motion clips in four hours, never judged.
  `--prune-oldest` now deletes the oldest clip nothing keeps however young it is; only the
  last hour is protected by age (`--prune-min-age` default `1h`, was `24h`). Clips kept
  only for faces keep their video while the newest fit in a quarter of `--max-size`;
  older ones give up their video and early window when room is needed and keep their
  sidecar (face report), key frames and crops. A clip kept for faces and for a label, an
  alert or mark, or the moment of an alert stays whole. A futile prune is retried after a
  minute, not ten. Same for every camera, no new flags.
- **A clip that is not kept is never silent**: every lost motion clip is a `WARNING` line
  in the collector's log (warnings and errors now show their level), its time goes to the
  collector's state file (`not_kept_at`, with `not_recording_since` for the disk guard),
  and `/status` in Telegram shows "⚠️ N clips not kept in 24 h" or "not recording since"
  on the camera's line ([docs/collect.md](docs/collect.md#clips-that-were-not-kept)).
- `vidette label draft` no longer draws contact sheets by default: drafts are reviewed in
  the bot with `/label`. `--sheets` (or `vidette label sheets DIR`) draws them for review
  without the bot. Review answers and alert buttons share one lock on `labels.yaml`.
- **The clip under an alert is the part about it** ([docs/telegram.md](docs/telegram.md#the-clip)),
  not the whole one or two minutes: from `notifications.telegram.clip_pad` (4 s) before
  the person or subject is first seen (the detector's sightings, the judge's person and
  subject frames) to `clip_pad` after the last time, at most `clip_max` (25 s), always
  holding the judge's subject; with nothing known, 10 s around the judge's best frame,
  else the first `clip_max` seconds. Cut by stream copy from the key frame before (0.04
  to 0.25 s on the test deployment's two-minute clips, 12 to 35 MB down to 2 to 8 MB),
  re-encoded fast only when no key frame is near; cut while the best frame goes out,
  once per alert. Early alerts, the whole clip that replaces the early one, and the same
  person's clips from other cameras are cut the same way. **🎞 Whole clip · 1:58** under
  the alert sends the whole recording (or its link). `clip_max: 0s` restores whole
  recordings. A failed cut sends the whole clip.
- **README** describes v0.2 as it works today: incidents from Frigate or clip folders,
  `vidette collect` (wake on motion, continuous, early windows, `--prune-oldest`), the
  judge with policy levels (local or cloud), the Telegram bot with feedback and
  questions, known people and anonymous identities, the other cameras, `vidette label`
  and `vidette eval`; a quickstart for a camera without Frigate; what is not built yet
  marked as roadmap. The badges say v0.2 is a development line and that the release
  badge shows the last release (v0.1.3); CI's badge follows `v0.2`.
  [Getting started](docs/getting-started.md) no longer says verdicts do not exist.
- **No hourly Telegram digest.** `notifications.telegram.digest_at` (21:00) sends the
  day's digest once, silently, only when something needs a look (confirmed events that
  woke nobody, unanswered alerts), in plain lines; `/status` gives the same for today so
  far. The day is recorded before sending, so a restart never repeats it.
  `digest_every` and `digest_settle` are ignored with a `vidette validate` warning.
- `vidette collect` keeps the camera's own clock (RTP timestamps) behind a restreamer too,
  with a jump guard on the input (`setts`): a packet more than 10 s after the previous
  one, or not after it, continues one frame later, so go2rtc splicing a reconnect no
  longer ends a clip at once or cuts the ring at every key frame. Arrival-time stamps
  turned delivery jitter into frozen pictures (measured: arrival pauses up to 13 s on a
  weak link, while the camera's timestamps of the same packets were even). The clip's
  `--max` is enforced by the collector from ffmpeg's progress (ffmpeg's `-t` reads the
  timestamps before the guard; a clip may run up to a second over).
  `--wallclock-timestamps` stays, no longer recommended.
- `vidette collect --continuous` cuts a clip as soon as the ring holds its end, reading the
  open segment, instead of waiting up to one segment (a minute) for it to finish.
- Clip folders take a `vidette collect` clip as soon as its sidecar is there (written
  last) instead of after `settle`, and list such a dataset every 2 s: settle and poll
  had added 14 s before the judge saw a clip.
- The verdict worker judges the newest waiting incident first; a backlog on a slow or
  shared model delays old clips, not the current one.
- A clip folder's incident id is the clip's full path: two folders that cut a clip in the
  same second no longer share one event. In a `vidette collect` dataset only `clips/` is
  read; the continuous mode's lookback ring (`ring/*.mkv`) never becomes an incident.
- Examples use documentation address ranges.
- Config: `understanding.vlm` is now `backend: none | local | cloud` with `local:` and
  `cloud:` sections (the v0.1 `provider`/`send` keys are rejected with a pointer).
- Config: new `frigate:` section; `cameras:`, retention, compaction, off-site, detector,
  tracker, faces and embeddings sections removed (a v0.1 config fails with a pointer to
  ADR-0009). Home Assistant discovery announces Frigate's cameras.
- Web app: Events (default), People (with Identities) and System pages; the header fits a
  phone screen.
- CI actions moved to node24 releases; the image no longer installs ffmpeg; compose builds
  from the checkout and drops the go2rtc sidecar.
- Release workflow: the `latest` image tag moves only to the newest stable tag
  (`v0.2.0-rc.1` publishes just `0.2.0-rc.1` and a GitHub pre-release; `v0.2.0` moves
  `latest`; a `v0.1.x` hotfix after it does not take `latest` back). Docker and release
  actions moved to their node24 majors.

### Removed (frozen at tag `nvr-core`)
- Recording, retention janitor, export, previews; go2rtc management and keep-warm holders;
  motion gate, YOLOX detector, IoU tracker and the Tier-2 event engine; RTSP and ONVIF
  adapters; camera, stream, recording and export API routes; Live, Review, Cameras and
  Setup pages. Dependencies `numpy` and `onnxruntime`.

### Fixed
- **The install docs, for people and for agents:** `docs/getting-started.md` clones the
  `v0.2` branch like the README; the launchd templates read `telegram.env` like every doc
  (they said `vidette.env`) and are filled in from the checkout's root instead of a fixed
  `~/development/vidette`; the docs `cd` into "your checkout"; the README names Node.js 20;
  the camera's address and the bot token are typed into an editor rather than on a command
  line the shell's history keeps.
- **Deep analysis no longer piles up frames while the model server is off.** With the
  model's machine switched off (08.12), every queued clip still had its frames extracted,
  failed with `network: cannot reach …`, and left them in `media_dir/deep-frames/`: 815 MB
  in one night, about 1,200 clips spent all three attempts, and the worker went straight
  on to the next. Now a request that cannot reach the server stops it preparing clips:
  nothing is extracted until a `GET <base_url>/models` gets any answer (no model, no key),
  asked after 1 min, doubling up to 15 min, so the rest of the queue keeps its attempts.
  And a failed attempt, for any reason, removes its frames: no verdict points at them and
  a retry extracts them again ([docs/deep.md](docs/deep.md)). Costs: one small GET per
  wait while the server is unreachable; less disk and CPU than before.
- **A time with no clip is no longer "nothing there".** Asked for the video of a time no
  clip of a camera covers (15.12: a man stood still by a fence for a minute and a half
  between two street clips), the bot said the camera had registered nothing. `clips_at`
  and `send_clips` now say, in the bot's language, that the camera has no clip for that
  span, that it records on motion and someone standing still starts no recording, and
  name its nearest clips before and after (within two hours); the assistant is told never
  to say a camera saw or registered nothing. The whole stay's «пропущено …» line says the
  same instead of «камера ничего не записала». The assistant's prompt: about 20 tokens
  more.
- **Continuous mode records in heavy rain (storm mode).** Motion in most frames (rain in
  77 % of them) gave one capped clip and then nothing until 2 s of quiet: an hour without
  a clip. While the gate waits for that quiet it now keeps the median changed area of the
  last minute as a baseline; 1.5 s at 2.5 times it (and below `--motion-max-area`) gives a
  clip of at most 30 s, "storm spike" (at most 12 an hour per camera, across reconnects),
  and 10 minutes without a clip give a 20 s "storm sample". Once a minute the log has the
  baseline's median and 90th percentile, to tune the factor. Storage: in a storm up to
  about 10 minutes of clips an hour per camera instead of 2; compute: a sort of a minute's
  areas per analysed frame while saturated.
- **A base station's camera: early windows with a picture, clips from the right stretch**
  ([ADR-0050](docs/architecture/adr/0050-a-base-stations-ring-keeps-the-picture-alone.md)).
  Its sound and picture are stamped on clocks that drift apart (the yard: 137 s → 146 s in
  half an hour), and the ring was cut by the sound's time: early windows kept no frame
  and their checks failed, clips kept a picture from another stretch. With `--base-station`
  the continuous ring now records the picture alone; the lead of ADR-0049 is measured on
  the first packets, not the streams' `start_time`; an early window without a frame is
  not written.
- **A waking camera's clips: frames from the picture, not the sound** ([ADR-0049](docs/architecture/adr/0049-sound-before-the-picture.md)). With sound
  recorded (ADR-0046), a camera behind a base station sends sound seconds before its first
  key frame; its clips began with sound only, and an early window of the first seconds had
  no picture at all, so frame extraction, the face check and the pre-filter failed on it
  ("Output file does not contain any stream"). Such a recording now keeps its picture
  alone, from its first frame, with the clip's time moved to it; every frame extraction
  maps the video stream explicitly.
- **A clip whose end does not decode lost its last key frame**
  ([ADR-0043](docs/architecture/adr/0043-a-clip-whose-end-does-not-decode-keeps-its-last-frame.md)):
  frames lost on the way from the camera right after a key frame leave the rest of that
  GOP undecodable, and after a clip's last key frame no later one makes up for it, so the
  seek wrote nothing ("cannot extract a frame at 8.2 s … Nothing was written"). The clip
  kept 3 key frames of 4 and the judge's frames from the clip failed as a whole (2 to 3 %
  of clips on a test deployment once its Wi-Fi fell back to 2.4 GHz). Such an instant now
  gets the last frame before it that decodes, with that frame's own time; a short clip's
  last instant past its last frame does too. A failure the CPU repeats no longer counts
  against the hardware decoder.
- **The local model's answers were cut off for lack of room** (ADR-0036): its 2048-token
  slot holds the prompt and the answer, prompts of 1817 to 1943 tokens left too little
  for a description in Russian, and 4 % of its answers ended mid-JSON as abstentions
  after 35 s each. The judge now measures (the server counts every prompt) and sends the
  largest frames that leave 220 tokens free, the optional text left out before a rule
  ever is; a refusal or a cut-off answer is asked once more at the size that fits.
- **A question in the bot failed when what was found did not fit the local model**
  ([ADR-0017](docs/architecture/adr/0017-subject-frames-other-cameras-and-questions.md)): a question plus
  the tools' results came to 2080 tokens on the 2048-token slot, and the answer was «the
  question and what was found did not fit the model». After such a refusal the assistant
  now cuts the tool results so the prompt leaves 250 tokens for the answer (characters
  per token taken from the refused prompt, with a 20 % margin) and asks again, at most
  twice; a question refused before any tool ran is still told plainly.
- Named cameras now mean only those cameras: `clips_at`/`send_clips` with `cameras`
  added the event's own clip whatever was named, so «the yard only» came back with the
  clip already seen.
- A long clip's person track had the wrong times past 150 frames (a clip over 150 s):
  `person_track` now spaces them as the frames were taken.
- A test of the preferences memory failed at night (it used the wall clock).
- **The cloud judge counted the household's reference photos as people present**
  ([ADR-0030](docs/architecture/adr/0030-reference-photos-before-the-scene.md)): with
  `share_identities` on it answered two or three people for one, so a household member
  alone woke everyone. The reference photos now come before the scene, apart from it,
  each right after a line naming it; the scene's frames follow, each labelled; the
  people count is asked for the scene only. Replayed on three real clips: one person each
  (two before), the household member on the stairs no longer an alert.
- **With `decides: cloud` a late local opinion could still send a second alert** when the
  cloud had answered "unsure". The first verdict now stands: the local opinion is kept on
  the event (the alert's line is edited, without a notification), never a late alert or
  a higher level.
- **"Probably the same person" only between two sure people, and only when the model
  agrees** ([ADR-0023](docs/architecture/adr/0023-same-person-by-look-needs-a-person-and-a-second-opinion.md)).
  An alert about an animal the detector had scored 0.476 as a person said it was probably
  the same person as a passer-by on another camera 260 s earlier (clothes 0.974). The
  clothing cue (`incident.look`) now links only when both events surely had a person
  (detector at least `incident.look_min_person`, 0.65, or the judge's count plus a box
  that sure; clothes only from such boxes, `look_min_box_px` 96 tall), the other event's
  judge did not say `passer_by`, the two people were within `link_within` (a late
  camera's lag only moves its moment earlier; the gap had been taken from the other
  clip's end, which ran on 118 s after its person) and the judge's model, shown the two
  best person crops, answers "yes" within `look_confirm_timeout` (90 s; up to three
  calls per alert, never before the alert's text). Anything else stays a `time` link,
  with the reason kept (`check`), and reads "someone was there around then" instead of
  "at the same time a person". A link that arrives after the alert's text now also sends
  the same person's frame and clip. On the stored alerts of the test deployment none of
  the five that had a clothes link would claim it now.
- **The whole clip an early alert promised always arrives.** "The whole clip comes in this
  message" could wait 9 minutes: in incident mode every camera's clips queued as people
  clips, the newest first, so the promised clip was passed over (and could have been
  dropped as too old without a word). It now goes before every other clip, is never
  dropped by age, and when the judge has not finished it within 2 minutes (busy, slow,
  unreachable, off) it is attached as it is with "the judge did not check the whole clip";
  a later verdict still edits the alert. Each release is logged with its reason.
- **Bot answers: a tool marker is never sent.** A model that wrote its call as text
  («[tool: send_clips]») had that sent as the answer. Such markers are run as the call
  they name and removed from any answer; "send more video" is answered without the model.
- **Telegram: no internal error reaches an alert.** A linked camera's event the judge could
  not judge put its raw error («network: cannot reach …») into the alert's `🔗` line. An
  undecided linked event is now its camera and time only, and no alert, digest, status
  line or bot answer shows why a verdict abstained (that stays in the log); a mosaic that
  could not be stitched says so without the error.
- **Telegram: an answer to an early alert becomes a label.** The answer was refused
  because the early alert's clip lives in `.early/`; it now labels the whole clip
  (`clips/<id>.mp4`), and an answer given while that is still recording is written when
  the clip is attached. A clip outside any dataset keeps the rating on the event and the
  alert says so in plain words, without the technical reason.
- **Telegram: no link to this machine.** Clips over `max_video_mb` were linked from
  `server.base_url` even when that was `127.0.0.1`, which no phone can open. Links are now
  built only from an address a phone can reach (`clip_url`, else `server.base_url`; never
  loopback, `localhost`, a home network address or `*.local`); without one the clip is
  sent as a file up to Telegram's 50 MB.
- **Telegram: an alert's text no longer waits for its frames and clip.** The text with
  the buttons goes to every recipient at once, first; the best frame, then the other frames
  with the clip follow as replies. A slow upload had held the text back 430 s for the
  first recipient and 480 s more for the second. One log line per alert and recipient
  times each step.
- **The assistant never sends the model's tool transcript** ("[tool_result] {…}"): copied
  tool calls and results are stripped, a call written as text is run, an empty answer is
  asked for again, then given plainly. "It was me, a test" marks an alert right and as a
  test, never a false alarm for calibration; "what about the other camera" is answered
  from the alert's incident links.
- **A Telegram outage no longer loses the evening digest or the alerts.** A digest
  Telegram did not take (no connection, `429`, `5xx`) is tried again with a growing pause,
  at once when the bot hears Telegram again, until `notifications.telegram.digest_until`
  (23:30), and never twice: one that may have arrived is not repeated. Alerts Telegram
  could not take wait in the database and go when it answers again, marked as late with
  the time they were due, for `late_alerts_for` (2 h); older ones are counted in one line
  and listed in the digest. Edits of alerts wait the same way. After 3 minutes without
  any answer the HTTP client is replaced by a new one (a long-running service once failed
  to connect for over an hour while the machine reached Telegram, and a restart fixed
  it). Every Bot API error now says whether the request may have arrived
  ([docs/telegram.md](docs/telegram.md#limits-and-failures)).

## [0.1.3] — 2026-07-09

Two live-tile fixes chasing the burst-publishing camera from v0.1.2 (its RTSP stream
appears and disappears with the camera's own recording sessions).

### Fixed
- **MSE could wait forever:** a stream WebSocket that opens but never delivers media left
  the tile in "connecting" indefinitely — it now falls back to snapshots (with the
  server's diagnosis) after 15 s without playback.
- **Live view never came back on its own:** a failed tile now quietly retries the live
  transports every 30 s, so live resumes the moment the camera publishes again — no
  manual Retry needed.

## [0.1.2] — 2026-07-09

Round two of field fixes for battery cameras, this time on permanent
power. Root cause of "camera doesn't load at all": Eufy serves exactly **one RTSP client**
at a time and holds dead sessions after unclean hangups, so every gateway connection churn
risked a minutes-long `404 Stream Not Found` lockout; meanwhile the recorder died on
startup probing and the v0.1.1 sleep backoff (then unconditional) kept it down for
5-minute stretches.

### Fixed
- **Recorder could not start against a degraded restream:** ffmpeg joined the gateway
  stream while its camera producer was still (re)connecting, gave up probing before any
  SPS/keyframe arrived and died with "dimensions not set / Could not write header" —
  12 consecutive deaths observed. The record command now probes up to 10 s
  (`-analyzeduration/-probesize`).
- **5-minute stall backoff applied to mains cameras:** the sleepy-camera protection from
  v0.1.1 is now opt-in via `power_profile: battery`; the default (`mains`) retries every
  failure within 30 s and never claims the camera is "probably sleeping".
- **Orphaned footage invisible after a crash:** segment files written but not yet indexed
  when the process died are now adopted at boot (real duration probed); truncated tails
  (no moov atom — unplayable) are removed instead of leaking disk forever.

### Added
- **`power_profile` per camera** (`mains` default | `battery`), in YAML and as a
  "Battery-powered camera" toggle in the camera form.
- **Keep-warm stream holders:** for mains cameras the server pins one lightweight
  consumer to the gateway so the camera connection never churns (no more single-client
  RTSP lockouts) and live view attaches instantly. Visible under `keepwarm` in
  `GET /api/v1/system`.
- **Live tiles explain themselves:** when a tile falls back to snapshots it now shows the
  recorder's actual diagnosis (`last_error`, also new in `GET /api/v1/cameras`),
  refreshed while degraded.

## [0.1.1] — 2026-07-09

Field fixes for battery cameras served over NAS-RTSP.

### Fixed
- **Data loss on hard VM kill:** SQLite now runs `synchronous=FULL` in WAL mode (every
  commit fsynced) and the WAL is checkpointed each janitor tick and on shutdown. Before:
  commits lived only in an unsynced WAL — macOS sleep hard-killing Docker Desktop's VM
  discarded them, including the admin account (hence the re-appearing setup wizard).
- **Sleeping-camera hammering:** a camera that stalls repeatedly (battery model asleep) now
  backs off up to 5 minutes instead of reconnecting every ~45 s — which kept the camera
  awake, drained its battery, leaked one orphaned gateway session per cycle (40 in
  10 minutes observed), and spammed `recorder.stalled` events (now rate-limited). Status
  text says the camera is probably sleeping and that recording resumes automatically.
- **Live view in containers:** WebRTC's SDP answer only carried STUN-discovered public-IP
  candidates with ephemeral ports — unreachable from a LAN browser, so tiles fell back to
  snapshots. Two-part fix: an **MSE transport** (fMP4 over an authenticated same-origin
  WebSocket, relayed to go2rtc — works in every topology) as automatic fallback, and a
  `server.webrtc_candidates` / `VIDETTE_WEBRTC_CANDIDATES` setting to advertise a LAN
  address for direct sub-second WebRTC.

### Added
- Player keep-alive pool: navigating away parks the connected stream for 60 s, so
  returning to Live re-attaches instantly instead of renegotiating.
- Tile status now names the transport (`live · webrtc` / `live · mse`).

## [0.1.0] — 2026-07-09

First tagged release: Watch (M1) + Detect (M2) complete, published as a multi-arch container
image on `ghcr.io/baadev/vidette`. See the highlights below and the GitHub release notes.

### Added — M2 completion + camera management UI
- **Camera management beyond YAML:** UI-created cameras live in the database and merge into
  the effective config at boot and on change (hot-apply restarts capture briefly); the
  hand-written YAML remains the IaC source of truth and is never rewritten — id collisions
  resolve to the file with a warning. CRUD API under `/api/v1/config/cameras` (+ ONVIF
  `discover`, per-camera `probe`), Cameras page in the web app, and an SVG zone editor
  (file-defined cameras get a copy-paste YAML snippet instead of silent file edits).
- Web push (VAPID): self-hosted keys (generated once, stored in the DB), subscription API,
  PWA manifest + service worker, subscribe/unsubscribe from the System page; expired
  subscriptions pruned on 404/410.
- MQTT + Home Assistant discovery: availability (retained + LWT), per-camera person
  occupancy, full event JSON, system events; reconnect with backoff; deliberately no
  per-frame motion chatter.
- Live WebSocket event stream (`/api/v1/ws`) with topic filters; the Events page updates
  live and falls back to polling while disconnected.
- Prometheus `/metrics` (hand-rolled exposition, bearer-token scrape): pipeline/recorder/
  disk/notification/bus/event series.
- Event favorites: star in the UI, `favorite=true` filter, and footage upgraded to the
  `favorite` retention class (unstar returns it to the `event` class).
- Event engine hardening: snapshot retry for open confirmed events (gateway-warmup race
  observed live), and confirmed events now upgrade their footage to the `event` retention
  class on close.
- Duration values round-trip through `model_dump(mode="json")` ("3d", not ISO-8601 "P3D").

### Added — M2 "Detect" (core)
- The understanding cascade, tiers 0–2: ffmpeg substream decoder → pure-numpy motion gate
  (EMA background, day/night damping) → YOLOX-tiny detector via ONNX Runtime (Apache-2.0
  model, sha256-pinned download, CoreML/CPU providers, lazy load with loud motion-only
  degrade) → two-stage IoU tracker with zone algebra (approach/dwell/touch/loiter/
  repeat-pass; `public` zones suppress passers-by before any alert logic).
- Event engine: one open event per camera, sensitivity-scaled promotion (policy geometric
  skeleton), snapshots at promotion, lazy clip materialization (remux), `event.confirmed` /
  `event.ended` on the internal bus; events API (list/get/snapshot/clip/feedback) replaces
  the M2 `501` stub; Events page in the web app (feed, chips, clips, 👍/👎).
- Notifications: dispatcher wired to the bus with `when:` rules; signed webhooks per the
  published contract (HMAC, timestamp-refreshing retries, stable delivery id) and Apprise
  channels (Telegram/Discord/100+); delivery failures become rate-limited system events and
  can never notify about themselves (loop guard).
- System events now mirror onto the bus under `system.*` so notification rules match the
  documented patterns.

### Added — M1 completion
- ONVIF adapter (beta): WS-Discovery (`vidette discover`), SOAP profiles → main/sub stream
  selection, WSSE PasswordDigest with HTTP-digest fallback, actionable probe diagnostics.
- Timeline scrub-strip previews: per-hour 1 fps strips generated in the background, served
  via `GET /api/v1/recordings/preview`, hover-scrub UI in Review.
- First-run wizard step 2: camera checklist with live probe/snapshot verification (Setup page).

### Changed
- **Eufy: NAS (RTSP) is the only integration path.** The planned bridge adapter over
  `eufy-security-ws` was removed before shipping — Anker's backend migration shut down the
  legacy API the community client relied on, so a bridge is not technically viable today.
  Eufy models with the built-in NAS (RTSP) feature connect through the plain `rtsp` adapter;
  `docs/cameras/eufy.md` was rewritten accordingly, and `vidette validate` now answers
  `adapter: eufy` with a hint pointing at the guide. (Roadmap rows for bridge live view,
  vendor events and HomeBase clip ingestion were withdrawn — marked blocked, not pretended.)

### Added — M1 "Watch" (in progress)
- Recording pipeline: managed go2rtc gateway (config generated from `cameras:`, atomic
  writes, hot reload, health), codec-copy fMP4 segment recorder with crash-only supervision
  (watchdog, exponential backoff, hour-rollover safety), SQLite segment index.
- Storage operations: retention runtime (per-camera overrides, pressure deletions that never
  touch events/favorites), disk watermarks + write probes, all failures as loud system events.
- Range export: remuxed MP4 jobs (single worker, path-safety checks) via API and UI.
- Auth: first-run admin bootstrap (no default credentials), scrypt password hashing,
  session cookies, scoped API tokens, uniform login errors with backoff.
- REST API v1: auth, cameras (with live recorder state), recordings + hourly summary +
  segment files, export jobs, stream endpoints with an authenticated WHEP proxy and snapshot
  proxy (go2rtc admin API stays private), system events.
- Web app: login + first-run wizard, WebRTC live wall with snapshot fallback and keyboard
  navigation, review page (hour strip, segment playback, MP4 export), system page.
- SQLite store (WAL) with append-only migrations; `aiosqlite`; single-writer discipline.
- Dockerfile ships ffmpeg; compose publishes only the WebRTC media port.

### Added — M0
- Project genesis (M0): architecture documentation and ADRs, selling README, roadmap with
  status legend, contribution/security/Claude guides, growth strategy and brand docs.
- Executable configuration schema (pydantic) with `${ENV}` interpolation, validator CLI
  (`vidette validate`) and API endpoint (`POST /api/v1/config/validate`), covered by tests.
- Typed protocols for camera adapters, pipeline tiers and notifiers; in-process event bus;
  retention planner (pure, tested); HMAC webhook signing (tested).
- FastAPI skeleton: `/healthz`, `/api/v1/system`, honest `501 designed` stubs for M1/M2 surface.
- Web app shell (React + Vite, dark theme) with live health status.
- Docker Compose stack: vidette + go2rtc sidecar, optional `vlm` profile (Ollama).
- CI: ruff, mypy (strict), pytest; web typecheck and build.
