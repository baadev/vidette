# Feature ledger

What Vidette can do for a person, how rare that is, and whether anyone asked for it. The
README's top, its capabilities list and the [launch drafts](README.md) take their order
from here: `headline` features lead, `list` features go in the full list, `silent` ones
are built and not advertised.

Last full review: 2026-11-20.

## How to keep this ledger

- **After every new user-facing feature, add an entry**, in the same change or the next
  one: a name, one line on what it does for a person, since when, its status, how others
  handle the same thing, the demand evidence, and a tier. A fix, or something that should
  simply work, gets one line in the silent table or nothing.
- **Re-assess the tiers once a month, and before every release or launch post.**
  Re-open the uniqueness links of every `headline` entry and search for anything new:
  this field moves every month. When another product ships the same thing, say so and
  lower the tier. Then bring the README's top, its capabilities list and the launch
  drafts in line with the new order.
- **Tiers.**
  - `headline`: rare, and people clearly want it. Lead with it.
  - `list`: a real capability that belongs in the full list, near the end if small.
  - `silent`: a fix, an internal improvement or table stakes. Build it; do not advertise it.
- **Status.** `live`: on `v0.2` and running on a test deployment (which is not the same as
  measured; see the README's status block). `experimental`: built, or being built, but not
  yet merged or not yet run on real footage for a week. Status marks in
  [ROADMAP.md](../../ROADMAP.md) stay the source of truth.
- **Rules for the cells.** A uniqueness cell names the products and links to their own
  docs or release notes, as of the review date; "not found" is said as such, never
  turned into "nobody has it". A demand cell links to public threads, with their
  engagement when visible. No accuracy claim without a `vidette eval` result on a named
  set ([CLAUDE.md](../../CLAUDE.md), directive 2). Nothing from any real deployment: no
  names, places, addresses, plates or faces.

## At a glance

| Feature | Tier | Status | Since |
|---|---|---|---|
| [Answer an alert in Telegram; the answer becomes a label](#answer-an-alert-in-telegram-the-answer-becomes-a-label) | headline | live | 2026-11-14 |
| [Your answers make one kind of alert quieter, never past a floor](#your-answers-make-one-kind-of-alert-quieter-never-past-a-floor) | headline | live | 2026-11-17 |
| [It measures itself on your own clips](#it-measures-itself-on-your-own-clips) | headline | live | 2026-11-14 |
| [A daily cap for the paid model that asks you first](#a-daily-cap-for-the-paid-model-that-asks-you-first) | headline | experimental | 2026-11-20 |
| [Useful or not useful: preferences inside hard rules](#useful-or-not-useful-preferences-inside-hard-rules) | headline | experimental | in progress |
| [Rules in plain words, with levels that decide who wakes](#rules-in-plain-words-with-levels-that-decide-who-wakes) | list | live | 2026-11-14 |
| [A cloud judge for the clips with people, the local model as fallback](#a-cloud-judge-for-the-clips-with-people-the-local-model-as-fallback) | list | experimental | 2026-11-20 |
| [Two judges, and who decides](#two-judges-and-who-decides) | list | experimental | 2026-11-20 |
| [Known people, recognised on your machine](#known-people-recognised-on-your-machine) | list | live | 2026-11-14 |
| [Test mode: the household counts as strangers for a while](#test-mode-the-household-counts-as-strangers-for-a-while) | list | experimental | 2026-11-21 |
| [Opt-in: the cloud judge may know the household](#opt-in-the-cloud-judge-may-know-the-household) | list | experimental | 2026-11-20 |
| [The household's own vehicles](#the-households-own-vehicles) | list | experimental | 2026-11-20 |
| [Questions in plain words, and MCP](#questions-in-plain-words-and-mcp) | list | live | 2026-11-15 |
| [Incidents across cameras](#incidents-across-cameras) | list | live | 2026-11-15 |
| [Labelling one clip at a time in the bot](#labelling-one-clip-at-a-time-in-the-bot) | list | live | 2026-11-20 |
| [Early alerts from the first seconds](#early-alerts-from-the-first-seconds) | list | live | 2026-11-15 |
| [A second look overnight on a home GPU](#a-second-look-overnight-on-a-home-gpu) | list | live | 2026-11-16 |
| [Strangers who come back, counted](#strangers-who-come-back-counted) | list | live | 2026-11-15 |
| [Privacy defaults: nothing about the household leaves unless you say so](#privacy-defaults-nothing-about-the-household-leaves-unless-you-say-so) | list | live | 2026-11-14 |
| [Cameras Frigate cannot use: `vidette collect` and clip folders](#cameras-frigate-cannot-use-vidette-collect-and-clip-folders) | list | live | 2026-11-14 |
| [A pre-filter that spends the model on clips with people](#a-pre-filter-that-spends-the-model-on-clips-with-people) | list | live | 2026-11-17 |
| [An evening digest only when something needs a look](#an-evening-digest-only-when-something-needs-a-look) | list | live | 2026-11-15 |
| [The camera's own detector as evidence](#the-cameras-own-detector-as-evidence) | list | experimental | 2026-11-20 |
| [One command to set up a Reolink camera, focus included](#one-command-to-set-up-a-reolink-camera-focus-included) | list | live | 2026-11-20 |
| [Frigate as a source; webhooks, Apprise, web push, MQTT](#frigate-as-a-source-webhooks-apprise-web-push-mqtt) | list | live | 2026-11-14 |
| [The bot in English or Russian](#the-bot-in-english-or-russian) | list | live | 2026-11-16 |
| [An encrypted archive on a machine of your own](#an-encrypted-archive-on-a-machine-of-your-own) | list | experimental | 2026-11-21 |
| [Vacation: nothing is deleted until you are back](#vacation-nothing-is-deleted-until-you-are-back) | list | experimental | 2026-11-21 |
| [Silent: built, not advertised](#silent-built-not-advertised) | silent | | |

## Headline

### Answer an alert in Telegram; the answer becomes a label

- **For you:** 👍 or 👎 under every alert; 👎 asks why (walked past, one of us, an animal,
  the light, right but not important, …). The answer is kept on the event and written as
  a reviewed label for that clip, so the evaluation set grows from everyday use. After
  an answer the buttons shrink to one that says what you chose; tapping it takes the
  answer back exactly.
- **Since:** 2026-11-14 (buttons, [ADR-0013](../architecture/adr/0013-telegram-bot.md));
  reasons and one-tap undo 2026-11-15
  ([ADR-0017](../architecture/adr/0017-subject-frames-other-cameras-and-questions.md)).
- **Status:** live. 🚧 in the roadmap: tested against a fake Telegram API, running on a
  test deployment.
- **Others:**
  - Telegram bots for Frigate send alerts and offer mute, pause, clip or snapshot
    buttons; none documents feedback:
    [frigate-notify](https://github.com/0x2142/frigate-notify) (417★),
    [frigate-telegram](https://github.com/OldTyT/frigate-telegram) (113★),
    [frigate-telegram-enhanced](https://github.com/Limoniak/frigate-telegram-enhanced) (23★).
  - Frigate's own feedback trains its detectors in its web UI (face training,
    classification, [Frigate+](https://docs.frigate.video/plus/) submissions), not what
    alerts.
  - [OpenVigil](https://github.com/sm26449/openvigil) (1★, AGPL, 2026) has verdict
    buttons in Telegram that build per-camera learned examples: the closest shape found.
  - Google's thumbs on its camera descriptions improve its model, not your alerts
    ([help](https://support.google.com/googlehome/answer/15542305?hl=en)).
- **Demand:**
  - Telegram is the channel many Frigate users build for themselves: the three bots
    above, and a Frigate "Telegram integration" idea with 14 comments
    ([discussion 10932](https://github.com/blakeblackshear/frigate/discussions/10932)).
  - The pain of answers that change nothing: the author of a face add-on wrote "there
    was no workflow to make that stop permanently — I was correcting the same mailman
    over and over"
    ([HA forum](https://community.home-assistant.io/t/faceid-trainable-face-recognition-for-frigate-with-a-proper-review-ui-home-assistant-app-standalone/1018333));
    a Frigate+ user needed "over 500 examples per camera to stop seeing people"
    ([discussion 20391](https://github.com/blakeblackshear/frigate/discussions/20391)).
  - Direct requests for "mark this face wrong" in Frigate got no reactions
    ([19711](https://github.com/blakeblackshear/frigate/issues/19711),
    [24404](https://github.com/blakeblackshear/frigate/issues/24404)).
- **Tier:** headline. The channel is clearly wanted, and answers that become data were
  found only in a one-star project.

### Your answers make one kind of alert quieter, never past a floor

- **For you:** after four 👎 and no 👍 on one scenario of one camera within two weeks,
  that scenario wakes you only when the judge is at least 90 % sure, then goes to the
  evening digest only. The bot says so in one line with an Undo button; one 👍 brings it
  back at once. Scenarios at a `wake: always` level never leave the alerts. Your policy
  file is never edited. `vidette policy dry-run` shows the effect on past days.
- **Since:** 2026-11-17 ([ADR-0020](../architecture/adr/0020-calibration-from-marks.md)).
- **Status:** live. ✅ in the roadmap: tested against fakes, replayed over a test
  deployment's last week.
- **Others:**
  - [Agent DVR](https://www.ispyconnect.com/docs/agent/ai-config) "Learning From
    Feedback" is a close equivalent: local, per camera; after three similar Incorrect
    marks it suppresses matching detections, Correct marks protect similar ones, a
    second click undoes a mark, Clear Learning resets the camera. It matches by
    picture similarity and has no protected floor.
  - Ring's Unusual Event Alert (beta, 2026) learns a home's routine by itself and says
    why an event was flagged; no user marks are documented
    ([Ring](https://ring.com/support/articles/97l0i/Ring-AI-Video-Descriptions-Single-Event-Alert-Beta)).
  - Frigate: not found; feedback trains detectors only.
  - Not found anywhere: a floor that keeps critical scenarios waking whatever the marks
    say, with each step announced in the chat where the marks were given.
- **Demand:** alert fatigue is the complaint everyone shares.
  - Wyze: "Irrelevant and excessive notifications are the #1 complaint from nearly all
    security camera users" ([Wyze](https://www.wyze.com/en-ca/blogs/smart-home/introducing-the-nbd-filter)).
  - Hacker News on Frigate, 602 points and 253 comments, with false positives from
    garden toys and trees ([HN](https://news.ycombinator.com/item?id=44794508)).
  - The most used Frigate notification blueprint, more than 140 pages, is mostly
    filters, cooldowns and silencing
    ([HA forum](https://community.home-assistant.io/t/frigate-mobile-app-notifications-2-0/559732)).
  - Silencing familiar faces on Eufy: 18,881 and 16,358 views
    ([1](https://community.eufy.com/t/how-to-disable-notification-for-familiar-faces/469916),
    [2](https://community.eufy.com/t/eufy-cam-3-disable-notifications-for-known-people-family/3622453)).
- **Tier:** headline, with care: Agent DVR has the plain version. Lead with the floor
  and the undo, not with "it learns".

### It measures itself on your own clips

- **For you:** `vidette eval` gives precision, recall and false alarms per day, with
  95 % intervals, on clips you labelled, next to trivial baselines. `vidette eval alerts`
  replays the alerts you rated through today's settings and lists every right alert a
  change would lose. `vidette policy dry-run` shows what a rule would have woken you for
  over the last days. No model call is needed to score what a running service already
  said.
- **Since:** 2026-11-14 (`vidette eval`); stored verdicts and the dry run 2026-11-17;
  rated-alert replay 2026-11-20 ([eval.md](../eval.md), [calibration.md](../calibration.md#dry-run-what-a-policy-would-have-done)).
- **Status:** live. ✅ in the roadmap. The numbers it has produced so far are small and
  weak, and the README says so.
- **Others:**
  - Not found anywhere: precision or a false-alarm rate measured on the user's own
    footage, or a rated-alert replay with a score.
  - Closest: UniFi Protect 6.0 previews a rule's matches over past events
    ([UniFi](https://blog.ui.com/article/introducing-protect-6-0)); Verkada estimates
    alerts per day before a rule is turned on
    ([Verkada](https://www.verkada.com/blog/introducing-ai-powered-alerts/)). Both count
    matches, not accuracy.
  - Frigate 0.18's Debug Replay loops a recorded clip through detection with changed
    settings, without metrics and not for its GenAI
    ([docs](https://docs.frigate.video/troubleshooting/dummy-camera)); Frigate+ publishes
    its model's precision on its own validation set
    ([docs](https://docs.frigate.video/plus/choosing_a_model)).
- **Demand:** indirect.
  - "Ability to rerun clip through object detection": 25 👍 since 2021, shipped as
    Debug Replay ([issue 1914](https://github.com/blakeblackshear/frigate/issues/1914)).
  - Vendors now preview rules over history (UniFi, Verkada), which says people want to
    try before they trust.
  - No request was found for a measured false-alarm rate. The demand is for trust,
    and this is how trust is earned.
- **Tier:** headline for technical audiences (Hacker News, r/selfhosted), where "how do
  you know it works?" is the first question. For everyone else, say it as "try a change
  on the alerts you already rated before it wakes anyone". Re-check the demand at every
  review.

### A daily cap for the paid model that asks you first

- **For you:** with a cloud judge on, reaching the day's dollar cap sends one Telegram
  question: keep going, or switch the paid model off. Off, the local model judges
  everything until you switch it back on; nobody answering, it stops by itself at three
  times the cap. Without the bot the cap is a plain stop.
- **Since:** 2026-11-20 ([ADR-0028](../architecture/adr/0028-a-daily-cap-that-asks.md)).
- **Status:** experimental. 🚧 in the roadmap: tested with stub clients and a fake Bot
  API; on a test deployment since 2026-11-20.
- **Others:** not found anywhere.
  - LLM Vision's event blueprint has a cooldown between runs (10 minutes by default,
    [blueprint](https://raw.githubusercontent.com/valentinfrlch/ha-llmvision/main/blueprints/event_summary.yaml)); Agent DVR a
    request interval and a token limit
    ([docs](https://www.ispyconnect.com/docs/agent/ai-servers)); Frigate's GenAI docs
    mention no budget ([docs](https://docs.frigate.video/configuration/genai/genai_config)).
  - Consumer products charge a flat subscription, so the question does not arise there.
- **Demand:**
  - A $1 Gemini budget gone in under a day after the free tier was cut
    ([discussion 21212](https://github.com/blakeblackshear/frigate/discussions/21212)).
  - A user whose family's comings and goings drive up API calls asks for rate limits;
    declined ([discussion 21498](https://github.com/blakeblackshear/frigate/discussions/21498)).
  - Quota errors from a free tier
    ([discussion 16526](https://github.com/blakeblackshear/frigate/discussions/16526)).
- **Tier:** headline, as part of "the cloud only where it pays". It is a small feature
  that removes the fear of a surprise bill.

### Useful or not useful: preferences inside hard rules

- **For you:** alerts are answered "useful" or "not useful" (with why: a mistake, right
  but not needed, one of us, …). Both judges are shown short examples of what this
  household found useful on each camera. A preference can move an alert to the digest
  and never silences a critical one; suggested rule changes come with an Apply button
  and are never written into the config by themselves.
- **Since:** being built on 2026-11-20; not on `v0.2` yet.
- **Status:** experimental. Mention it in the README only once it is merged and has a
  week of real answers.
- **Others:** example-based learning exists: Agent DVR (above);
  [Spot AI Iris](https://www.spot.ai/blog/introducing-iris-the-first-natural-conversation-ai-agent-builder-for-security-cameras)
  agents are trained with about 20 positive and negative images; Arlo Custom Detection
  from a few snapshots. Not found: a household's preferences fed to a vision model as
  examples, bounded by the policy's hard rules, with rule suggestions the person
  applies.
- **Demand:** as for the entry above: alert fatigue.
- **Tier:** headline once it works, because it is the next step of the two entries
  above. Until then, nothing public.

## List

### Rules in plain words, with levels that decide who wakes

- **For you:** "Wake us when someone tries to get in; ignore passers-by, couriers, cats
  and headlights", split into levels: `always` wakes even for the household,
  `unless_known` stays in the digest when the face check knows everyone, `never` is
  only the digest. A vision model names one scenario and the frames that show it; a
  scenario no frame shows is an abstention, never an alert.
- **Since:** 2026-11-14 (the judge and levels,
  [ADR-0013](../architecture/adr/0013-telegram-bot.md)); the subject frames rule
  2026-11-15 ([ADR-0017](../architecture/adr/0017-subject-frames-other-cameras-and-questions.md)).
- **Status:** live. 🚧 in the roadmap: running on a test deployment, not measured.
- **Others:** common now.
  - Frigate 0.17+ review summaries take a plain-language `activity_context_prompt` and
    answer with a summary and a threat level 0 to 2; the summary is shown in its
    notifications, and the docs show no routing by the level ([docs](https://docs.frigate.video/configuration/genai/genai_review)).
    A PR to suppress notifications below a threat level was closed unmerged on
    2026-10-29; the maintainer suggested handling it externally for now
    ([PR 24804](https://github.com/blakeblackshear/frigate/pull/24804)).
  - LLM Vision's event blueprint (v1.6.0) has an experimental "Important" option: the
    model sorts events by importance, unimportant ones send nothing, and "Critical
    events override 'Do Not Disturb' settings"
    ([blueprint](https://raw.githubusercontent.com/valentinfrlch/ha-llmvision/main/blueprints/event_summary.yaml)).
    Agent DVR's Ask AI turns a question about each picture into tagged actions
    ([docs](https://www.ispyconnect.com/docs/agent/ai-config)).
  - Commercial: Swann "Notify Me When" ([Swann](https://uk.swann.com/pages/notify-me-when/)),
    Google Home camera automations described in words
    ([9to5Google](https://9to5google.com/2026/05/27/google-home-camera-automation-more/)),
    UniFi AI Key ([UniFi](https://blog.ui.com/article/unifi-protect-updates-ai-key-protect-5-2)),
    Reolink's announced prompt-based alerts with levels L1 to L4
    ([Reolink](https://reolink.com/us/lp/reoneura/)), Verkada, Rhombus, Coram, Ambient.
  - Explanations in words are standard: Frigate's notifications show the GenAI title and
    summary ([docs](https://docs.frigate.video/configuration/notifications)); Scrypted
    sends AI summaries ([docs](https://docs.scrypted.app/scrypted-nvr/ai-summaries.html));
    Google ([blog](https://blog.google/products/google-nest/gemini-for-home-launch/)),
    Ring ([Amazon](https://www.aboutamazon.com/news/devices/ring-video-descriptions-gen-ai)),
    Arlo and Wyze ([terms](https://www.wyze.com/pages/terms-for-descriptive-alerts))
    describe clips in their notifications, mostly on a paid plan.
  - Less common: who wakes per level (`unless_known`, `always` even for the household),
    and "no frame that shows it, no alert".
- **Demand:** strong.
  - LLM Vision (1.5k★,
    [repo](https://github.com/valentinfrlch/ha-llmvision)) and its blueprint thread, "AI
    decides whether you should be notified", 11+ pages
    ([HA forum](https://community.home-assistant.io/t/camera-frigate-intelligent-ai-powered-notifications/785335)).
  - "Filter down the 2 or 3 thousand alerts I have per day to only the most relevant"
    ([discussion 14654](https://github.com/blakeblackshear/frigate/discussions/14654)).
- **Tier:** list. It is what Vidette is, so the README's first lines say it, but it is no
  longer rare: describe it, never call it unique.

### A cloud judge for the clips with people, the local model as fallback

- **For you:** the local model judges everything by default. Optionally, clips in which
  the pre-filter saw a person go to a cloud model (Claude through Anthropic's SDK, or any
  OpenAI-compatible one); when the cloud gives no answer (no key, no network, a timeout,
  the budget spent) the local model judges, and the verdict says so.
- **Since:** 2026-11-20 ([ADR-0026](../architecture/adr/0026-cloud-judge-for-candidates.md)).
- **Status:** experimental. 🚧 in the roadmap; running on a test deployment since
  2026-11-20.
- **Others:** LLM Vision retries with a fallback provider (since v1.5.0), "helpful if
  you get rate-limited or run out of credits"
  ([docs](https://llmvision.gitbook.io/getting-started/setup/settings.md)); Frigate 0.18
  sets one provider per role, no fallback documented
  ([docs](https://docs.frigate.video/configuration/genai/genai_config)); Agent DVR lets
  alerts through when its AI server is down. Frigate's GenAI already runs only on
  tracked objects, so "only clips with something in them" is not new either.
- **Demand:** the cost threads under the daily cap above; keeping indoor footage local
  while using a cloud model elsewhere, 6 ❤️
  ([issue 16159](https://github.com/blakeblackshear/frigate/issues/16159)).
- **Tier:** list. The fallback exists elsewhere; what is rarer is the cap that asks.

### Two judges, and who decides

- **For you:** `mode: compare` has the cloud and the local model judge every clip with a
  person; `decides: either | cloud | local` says whose alert goes out when they disagree.
  The alert shows both opinions in one line; the first verdict stands and a late second
  opinion never sends a second alert with `decides: cloud`. `vidette eval alerts
  --opinions` scores each way of deciding on the alerts you rated, with no model call.
- **Since:** 2026-11-20 ([ADR-0027](../architecture/adr/0027-two-judges-who-decides.md),
  [ADR-0030](../architecture/adr/0030-reference-photos-before-the-scene.md)).
- **Status:** experimental. 🚧 in the roadmap: no week of real opinions yet.
- **Others:** not found. Self-hosted tools cascade (a detector, then a vision model);
  commercial products with two stages end with a person deciding
  ([SimpliSafe Active Guard](https://www.techlicious.com/blog/simplisafe-active-guard-outdoor-monitoring-officially-launches/),
  [Deep Sentinel](https://www.deepsentinel.com/how-it-works)).
- **Demand:** not found. Nobody asks for two models; people ask for fewer wrong alerts
  at a known price.
- **Tier:** list. Rare, but its value shows only as a number in `vidette eval alerts
  --opinions`. Say it in a sentence, not a headline.

### Known people, recognised on your machine

- **For you:** opt-in local face recognition for people who agreed to be enrolled, so an
  `unless_known` level stays quiet for the household, and with `known_people: quiet` even a
  critical one when the face check is sure only the household is there; anyone else, or
  any doubt, still wakes, and an unreadable face is never assumed to be one of yours.
- **Since:** 2026-11-14 ([ADR-0012](../architecture/adr/0012-known-people.md)); familiar
  people and reversible decisions 2026-11-15
  ([ADR-0016](../architecture/adr/0016-every-face-reversible-decisions.md)); quiet at
  every level 2026-11-21
  ([ADR-0037](../architecture/adr/0037-only-the-household-in-view.md)).
- **Status:** live. 🚧 in the roadmap: small faces on security cameras are often
  unreadable; no accuracy figure.
- **Others:** table stakes. Frigate 0.16+ face recognition
  ([docs](https://docs.frigate.video/configuration/face_recognition)); eufy BionicMind,
  local ([eufy](https://www.eufy.com/blogs/security-camera/facial-recognition-security-camera));
  Ring Familiar Faces, stored in the cloud
  ([Ring](https://ring.com/gb/en/support/articles/z3yhg/familiar-faces)); Google, Arlo.
- **Demand:** strong: the Eufy threads on familiar faces above; a "low noise" Frigate
  blueprint added known-face suppression on request
  ([HA forum](https://community.home-assistant.io/t/frigate-ai-notification-multi-camera-include-exclude-zones-llmvision-low-noise/937467)).
- **Tier:** list. Expected, not special; the safety rule (critical wakes even for the
  household) is the line worth a sentence.

### Test mode: the household counts as strangers for a while

- **For you:** once the household's own movements stop waking anyone, a test of your own
  (trying the door, the gate, your car) stops waking anyone too. `/test` in the bot makes
  the household count as strangers on every camera for 15 minutes (or 60), so the test
  wakes you the way a stranger would; its alerts say «🧪 Test mode until 21:15» and stay
  out of the useful rate, the labels, the evaluation and what the judges learn. It ends
  by itself and says so once.
- **Since:** 2026-11-21 ([docs/telegram.md](../telegram.md#test-mode)).
- **Status:** experimental. 🚧 in the roadmap: tested against a fake Telegram API and a
  scripted judge; not yet used for a real staged test.
- **Others:** alarm systems have a timed test mode, the other way round: alarms still
  sound and the monitoring centre is not called (abode, 30 minutes,
  [help](https://help.goabode.com/en/articles/8940986-testing-your-system-test-mode);
  Xfinity, 30 minutes,
  [support](https://www.xfinity.com/support/articles/xhs-test-alarm)). Not found on the
  review date: a camera product that lifts its own known-face quiet for a test.
- **Demand:** not measured; it came up on a test deployment as soon as the quiet rule
  for known people was turned on.
- **Tier:** list, near the end. Small, but it is what makes the quiet rule trustworthy.

### Opt-in: the cloud judge may know the household

- **For you:** off by default. Turned on, the cloud judge hears the enrolled people's
  names and sees up to two of their enrolled face crops each (six in all), in a
  labelled block before the scene, so "one of ours" stops waking everyone when the local
  check cannot read a far face.
- **Since:** 2026-11-20 ([ADR-0029](../architecture/adr/0029-cloud-judge-may-know-the-household.md),
  [ADR-0030](../architecture/adr/0030-reference-photos-before-the-scene.md)).
- **Status:** experimental. 🚧 in the roadmap: effect not yet measured.
- **Others:** LLM Vision's memory (v1.4.0, beta) stores reference images with a
  description and sends them to the model when `use_memory` is on; its example is "pictures of members of
  your household to identify them"
  ([release](https://newreleases.io/project/github/valentinfrlch/ha-llmvision/release/v1.4.0)).
  Frigate's object-description prompts can include a recognised name (`{sub_label}`).
- **Demand:** strong for recognising the household (above); weak for sending faces to a
  vendor, which many people refuse.
- **Tier:** list. Not rare; what is worth saying is that it is off by default and says
  what it sends.

### The household's own vehicles

- **For you:** describe your cars (optionally a plate and a reference photo) and where
  they stand. Both judges say which one a person touches, opens or leans into; anyone the
  face check did not recognise at them is raised to the alerting scenario, the
  recognised household is lowered to ordinary use. "🚗 Our vehicle: … · the person is
  not recognised as one of us".
- **Since:** 2026-11-20 ([ADR-0032](../architecture/adr/0032-the-household-s-own-vehicles.md)).
- **Status:** experimental. 🚧 in the roadmap: no week of real footage yet; untested on a
  real touch.
- **Others:** Arlo labels known vehicles by name
  ([Help Net Security](https://www.helpnetsecurity.com/2024/09/24/arlo-secure-5/)); UniFi
  and Frigate map known plates
  ([Frigate](https://docs.frigate.video/configuration/license_plate_recognition)); Google
  automations react to "your car leaving the driveway"; Frigate's default review prompt
  lists "testing door or vehicle handles" as suspicious. Not found: a built-in "a
  stranger at our car" rule tied to the household's faces.
- **Demand:** the problem is real (car door checkers and catalytic converter thefts are
  long-running IPCamTalk topics, e.g.
  [door checkers](https://ipcamtalk.com/threads/door-checker-criminal-scum.20242/post-194743)),
  but nobody asks for this rule by name.
- **Tier:** list. Promote to headline if a week of footage shows it catches what people
  fear without alerting on the household itself.

### Questions in plain words, and MCP

- **For you:** "Where else was this person?", "what happened at the gate after 9?",
  answered in the chat from events, clips and identities, on the local model by
  default; the same read-only tools over MCP.
- **Since:** 2026-11-15 ([assistant.md](../assistant.md)).
- **Status:** live. 🚧 in the roadmap: answers take minutes on a shared model.
- **Others:** common. Frigate 0.18 ships a tool-calling Chat
  ([release](https://newreleases.io/project/github/blakeblackshear/frigate/release/v0.18.0-beta1));
  LLM Vision answers through Assist; DeepCamera (3.1k★) chats in Telegram, Discord or
  Slack ([repo](https://github.com/SharpAI/DeepCamera)); Home Assistant and Agent DVR
  serve MCP. Commercial: Google Ask Home, Ring Smart Video Search, Arlo, UniFi, Reolink
  Home Hub 2.
- **Demand:** real: Frigate's Chat discussion, 11 votes and 33 comments
  ([discussion 23086](https://github.com/blakeblackshear/frigate/discussions/23086));
  natural-language video search on HN, 438 points
  ([HN](https://news.ycombinator.com/item?id=47503617)). Frigate MCP servers have little
  traction ([mcp-frigate](https://glama.ai/mcp/servers/dedsxc/mcp-frigate), 14★).
- **Tier:** list.

### Incidents across cameras

- **For you:** an alert names the other cameras' events within minutes (the same face;
  with the opt-in clothing cue, "probably the same person" only when the model agrees;
  else only the time), sends the same person's clip, and every camera keeps everything
  for ten minutes after it. "📹 Other cameras" sends one mosaic video of every camera at
  that moment.
- **Since:** 2026-11-15 (the other cameras,
  [ADR-0017](../architecture/adr/0017-subject-frames-other-cameras-and-questions.md));
  links and incident mode 2026-11-17
  ([ADR-0022](../architecture/adr/0022-incidents-across-cameras.md),
  [ADR-0023](../architecture/adr/0023-same-person-by-look-needs-a-person-and-a-second-opinion.md)).
- **Status:** live. 🚧 in the roadmap: clip-folder cameras only.
- **Others:** eufy has spliced cross-camera tracking since 2023, locally
  ([9to5Mac](https://9to5mac.com/2023/09/27/eufy-security-cameras-tracking/)); UniFi
  Protect 6.0 finds a person on other cameras
  ([UniFi](https://blog.ui.com/article/introducing-protect-6-0)); Google uses clothing
  when no face is visible; Frigate 0.18 groups exports into Cases by hand
  ([release](https://github.com/blakeblackshear/frigate/releases/tag/v0.18.0)).
- **Demand:** weak: a 2023 discussion with 2 votes
  ([7394](https://github.com/blakeblackshear/frigate/discussions/7394)); a 2026 issue
  closed the same day, "requested before"
  ([23289](https://github.com/blakeblackshear/frigate/issues/23289)).
- **Tier:** list.

### Labelling one clip at a time in the bot

- **For you:** a model drafts labels; `/label` sends each draft as a short video with the
  model's guess and six buttons; the next clip follows; ↩️ corrects an answer within
  48 hours. Contact sheets and replies by number work without the bot.
- **Since:** 2026-11-14 (drafts and contact sheets); in the bot 2026-11-20
  ([label.md](../label.md#in-telegram-one-clip-at-a-time)).
- **Status:** live. 🚧 in the roadmap: running on a test deployment.
- **Others:** OpenVigil's Telegram verdicts (above); Frigate labels in its web UI only
  (face training, the classification wizard).
- **Demand:** weak: Frigate+ workflow discussions with a few votes
  ([17497](https://github.com/blakeblackshear/frigate/discussions/17497),
  [16787](https://github.com/blakeblackshear/frigate/discussions/16787)).
- **Tier:** list. A tool for people who measure; it feeds the headline above.

### Early alerts from the first seconds

- **For you:** `vidette collect --early 8s` sends the first seconds of a recording to the
  judge while the camera still records; a critical scenario alerts at once, and the same
  message is updated when the whole clip has been judged.
- **Since:** 2026-11-15 ([ADR-0015](../architecture/adr/0015-truthful-timing-and-early-verdicts.md)).
- **Status:** live.
- **Others:** an established pattern. LLM Vision sends a snapshot at once and updates
  the same notification with the summary; Frigate's Home Assistant guide updates a
  notification as a better picture arrives
  ([docs](https://docs.frigate.video/guides/ha_notifications)).
- **Demand:** GenAI descriptions arrive only after the tracked object ends
  ([discussion 14654](https://github.com/blakeblackshear/frigate/discussions/14654)); Eufy
  users trade speed for recognition (the familiar-faces thread above).
- **Tier:** list.

### A second look overnight on a home GPU

- **For you:** the day's clips with people or vehicles get a slower look by a bigger model
  (eight frames, describe then decide) whenever its slot is free, mostly at night, always
  yielding to live calls; where it disagrees with the live verdict the clip becomes a
  labelling draft, and the evening digest quotes it.
- **Since:** 2026-11-16 ([ADR-0019](../architecture/adr/0019-deep-analysis.md)).
- **Status:** live. 🚧 in the roadmap: not measured against the live judge.
- **Others:** Frigate builds a report of suspicious review items on request; a blueprint
  does a deeper video pass after each event
  ([HA forum](https://community.home-assistant.io/t/frigate-ai-notification-intelligent-security-camera-automation-version-0-43/887614));
  aegis-analyst (1★) writes a daily digest with Ollama. Not found: re-judging the day on a
  shared GPU slot that yields to live calls.
- **Demand:** weak. Generic "run the AI on another box" threads; no request found for
  "use my gaming PC when it is idle".
- **Tier:** list.

### Strangers who come back, counted

- **For you:** opt-in, off by default: every face found becomes a number ("stranger #12,
  3rd time today"), never a name unless someone types one; a policy may raise its level
  when the same face returns; unnamed numbers are deleted after 30 days.
- **Since:** 2026-11-15 ([ADR-0014](../architecture/adr/0014-anonymous-identities.md),
  [ADR-0016](../architecture/adr/0016-every-face-reversible-decisions.md),
  [ADR-0018](../architecture/adr/0018-identity-merge-pass.md)).
- **Status:** live. 🚧 in the roadmap: no accuracy figure; most faces on street cameras
  are too small to count.
- **Others:** counting visits was not found anywhere. FaceID (39★) clusters unknown faces
  ([repo](https://github.com/SkyTechNerds/faceid)); Ring lets you browse unfamiliar
  profiles; Verkada Smart Lists for businesses
  ([help](https://help.verkada.com/verkada-cameras/configuration-and-setup/camera-smart-lists)).
- **Demand:** weak: Frigate requests closed with no reactions
  ([21378](https://github.com/blakeblackshear/frigate/issues/21378),
  [19692](https://github.com/blakeblackshear/frigate/issues/19692)).
- **Tier:** list, near the end. Biometric data of people who never agreed: never in a
  launch post's first screen.

### Privacy defaults: nothing about the household leaves unless you say so

- **For you:** the judge runs on your network; a cloud judge is a separate config section
  and a confirmation, and by default gets the clip's frames only: no name, face crop,
  embedding or reference photo. No telemetry, no account, no default credentials.
- **Since:** 2026-07-09 (v0.1 principles); the cloud rules 2026-11-20
  ([ADR-0026](../architecture/adr/0026-cloud-judge-for-candidates.md)).
- **Status:** live; tests pin the defaults.
- **Others:** local-first is the norm in self-hosted tools (Frigate, Scrypted, Blue Iris,
  Agent DVR) and in UniFi's, Reolink's and eufy's local AI.
- **Demand:** strong: keep indoor footage off the cloud
  ([issue 16159](https://github.com/blakeblackshear/frigate/issues/16159)); "im not going
  to upload thumbnails to the cloud"
  ([discussion 14654](https://github.com/blakeblackshear/frigate/discussions/14654));
  end-to-end-encrypted cameras on HN, 551 points
  ([HN](https://news.ycombinator.com/item?id=42284412)).
- **Tier:** list. It stays in the README's privacy section; it is expected, not a
  differentiator.

### Cameras Frigate cannot use: `vidette collect` and clip folders

- **For you:** any folder of finished clips is a source; `vidette collect` fills one from
  an RTSP camera that wakes on motion (battery cameras, `--base-station`) or streams all
  the time (`--continuous`, a motion gate on the sub-stream).
- **Since:** 2026-11-14 ([ADR-0010](../architecture/adr/0010-clip-folders.md),
  [ADR-0011](../architecture/adr/0011-continuous-collect.md)).
- **Status:** live.
- **Others:** Frigate "is only meant to run with line powered 24/7 streaming cameras"
  ([issue 4382](https://github.com/blakeblackshear/frigate/issues/4382)).
- **Demand:** people keep trying battery cameras with Frigate, each thread with little
  engagement ([HA forum](https://community.home-assistant.io/t/proof-of-concept-feeding-eufys-intermittent-rtsp-streams-from-wifi-battery-cameras-to-frigate/636762),
  [discussion 24769](https://github.com/blakeblackshear/frigate/discussions/24769)).
  Our own test deployment says battery cameras behind a base station make weak footage.
- **Tier:** list.

### A pre-filter that spends the model on clips with people

- **For you:** a small detector on your machine sorts clips into judge now (people
  first), later, or skip (nobody there, only light or the usual movement), so a slow
  model reaches the clips that matter. Nothing is skipped without the detector having
  looked.
- **Since:** 2026-11-17 ([ADR-0021](../architecture/adr/0021-pre-filter-before-the-judge.md)).
- **Status:** live. 🚧 in the roadmap: replayed and running on a test deployment.
- **Others:** a standard cascade (Frigate, Blue Iris with CodeProject.AI, Agent DVR).
- **Demand:** not a separate want; it serves the alerts.
- **Tier:** list, near the end.

### An evening digest only when something needs a look

- **For you:** one silent message at 21:00, only when an alert went unanswered or
  something was confirmed without waking anyone; `/status` gives the same any time.
- **Since:** 2026-11-15 ([ADR-0017](../architecture/adr/0017-subject-frames-other-cameras-and-questions.md)).
- **Status:** live.
- **Others:** Google Home Brief, Reolink's Smart Summary (announced), Frigate's report on
  request, Seemour for Ring.
- **Demand:** weak: a Ring request with no votes
  ([Ring forum](https://community-ring.sprinklr.com/t/send-a-summary-of-night-movement-every-morning/265096)).
- **Tier:** list, near the end.

### The camera's own detector as evidence

- **For you:** a Reolink camera's onboard person and animal detection is recorded with
  each clip; opt-in per camera, a clip where the camera saw a person is judged first and
  one where it saw only an animal (and Vidette's detector nobody) is not judged.
- **Since:** 2026-11-20 ([ADR-0024](../architecture/adr/0024-camera-onboard-ai-as-evidence.md)).
- **Status:** experimental. Ships off; no measured effect yet.
- **Others:** Home Assistant's Reolink integration exposes these detections as sensors
  ([docs](https://www.home-assistant.io/integrations/reolink/)); Scrypted can use the
  camera's AI ([docs](https://docs.scrypted.app/scrypted-nvr/camera-ai.html)); Blue Iris
  takes camera triggers. Frigate does not.
- **Demand:** moderate: "use ONVIF/camera events", 7 👍 and about 30 comments since 2022
  ([issue 3485](https://github.com/blakeblackshear/frigate/issues/3485)).
- **Tier:** list, near the end.

### One command to set up a Reolink camera, focus included

- **For you:** `vidette camera setup-reolink` turns on RTSP and ONVIF, sweeps the focus
  of a varifocal camera over the region you care about and keeps the sharpest position,
  writes the stream files and prints the collector command.
- **Since:** 2026-11-20 ([camera-ai.md](../camera-ai.md#setting-up-a-new-reolink-camera)).
- **Status:** live; used on a test deployment's cameras.
- **Others:** not found. Frigate's camera wizard finds and tests streams but does not
  switch RTSP on ([docs](https://docs.frigate.video/configuration/cameras)); Home
  Assistant exposes Reolink focus controls.
- **Demand:** niche: Reolink's own article on autofocus losing focus between day and night
  ([Reolink](https://support.reolink.com/hc/en-us/articles/360005195173-Reolink-Cameras-Auto-Focus-Not-Working)).
- **Tier:** list, at the end.

### Frigate as a source; webhooks, Apprise, web push, MQTT

- **For you:** Frigate's review items over MQTT and its HTTP API, read-only; confirmed
  events out to signed webhooks, Apprise (100+ services), web push and MQTT with Home
  Assistant discovery.
- **Since:** 2026-07-09 (notifications, v0.1.0); the Frigate source 2026-11-14.
- **Status:** live. The Frigate path is tested on fixtures, not yet on a live Frigate.
- **Others:** table stakes for integrations.
- **Tier:** list, at the end.

### The bot in English or Russian

- **For you:** every phrase of the bot in one catalog per language; the judge's words
  follow.
- **Since:** 2026-11-16.
- **Status:** live.
- **Tier:** list, at the end.

### An encrypted archive on a machine of your own

- **For you:** a week (or as much as fits) of clips on another computer, a NAS or a USB
  disk, copied at night at a rate you set. Each clip is encrypted on the Vidette machine
  before it leaves, so the other machine only holds ciphertext; each copy is checked
  against its checksum before it counts, and only then may the local clip go. Restore a
  day or one clip with one command, or with `age` and `tar` alone.
- **Since:** 2026-11-21 ([ADR-0035](../architecture/adr/0035-rings-in-ram-an-encrypted-archive-and-vacation.md)).
- **Status:** experimental. Tested against a folder and a fake SSH host; first nights on
  a test deployment pending.
- **Others:**
  - Frigate has no off-site copy; users script rclone or Python uploaders, without
    encryption, and note that files are uploaded before Frigate knows if they matter
    ([discussion 4315](https://github.com/blakeblackshear/frigate/discussions/4315),
    [discussion 2689](https://github.com/blakeblackshear/frigate/discussions/2689),
    [a write-up](https://helgeklein.com/blog/how-to-sync-backup-frigate-nvr-recordings-to-offsite-cloud-storage/)).
  - Blue Iris uploads clips over FTP or FTPS and does not delete old ones there
    ([IPCamTalk](https://ipcamtalk.com/threads/ftp-backup-off-site-backup.78825)).
  - Synology Surveillance Station is the closest: Archive Vault copies recordings to
    another Synology on a schedule with a bandwidth limit, and C2 Backup for
    Surveillance encrypts client-side, but into Synology's paid cloud
    ([C2](https://c2.synology.com/en-us/surveillance),
    [recording features](https://www.synology.com/surveillance/feature/recording_playback)).
  - The camera vendors' clouds (Reolink, Eufy, Ring) are subscriptions to their servers.
  - Not found: client-side encrypted copies to any machine you already own, with
    retention on both sides tied to what the alerts and labels still need.
- **Demand:** the Frigate threads above (people building it themselves); no larger
  thread found. Modest, but it is the standard advice for any recorder that can be
  stolen with the footage on it.
- **Tier:** list. Not rare enough to lead (Synology has most of it); a solid line in the
  capabilities list.

### Vacation: nothing is deleted until you are back

- **For you:** one tap in the bot (/vacation) and nothing is deleted, here or in the
  archive, until you turn it off; the archive copies every hour instead of every night.
  `/status` says it is on.
- **Since:** 2026-11-21 ([ADR-0035](../architecture/adr/0035-rings-in-ram-an-encrypted-archive-and-vacation.md)).
- **Status:** experimental.
- **Others:** not found as a feature. Recorders have fixed retention settings: overwrite
  after N days, or a number of days that is never overwritten
  ([Reolink](https://support.reolink.com/hc/en-us/articles/900003747226),
  [a Reolink forum answer](https://community.reolink.com/post/9412)); arming modes
  (Home / Away) in consumer apps change alerts, not retention.
- **Demand:** no thread found asking for it by name; the owner of a test deployment asked
  for it.
- **Tier:** list, near the end: small, convenient, unproven demand.

## Silent: built, not advertised

Fixes, internals and table stakes. They are documented where someone needs them to use
the product; they are not selling points.

| What | Since | Why silent |
|---|---|---|
| The ring in RAM (`--ring-dir`): the SSD sees only kept clips | 2026-11-21 | Table stakes: Frigate's install docs suggest a tmpfs for its segment cache to spare the SSD ([installation](https://docs.frigate.video/frigate/installation)). |
| A person's clip never waits behind the local model; clips read by the video decoder; room for the local model's answer ([ADR-0036](../architecture/adr/0036-a-candidate-waits-for-nothing-it-does-not-need.md)) | 2026-11-21 | Speed is table stakes: every NVR answers in seconds. Worth a number in the README's status block once a week of live timelines measures it, not a feature. |
| Cameras added from the web app, camera health, the setup checklist | 2026-11-20 | Table stakes: every recorder adds cameras in its UI (Frigate 0.17+ has a camera wizard). The quickstart points to it as usage. |
| Camera tags for clips (`devices:`, picture quality) | 2026-11-20 | Dataset hygiene for `vidette eval`. |
| Pruning: a new clip beats an old one nobody needs | 2026-11-20 | A fix: a full folder should never stop a camera. |
| Motion gate on the sub-stream, clips from the main stream | 2026-11-20 | Standard practice in Frigate. |
| The reference photos come before the scene | 2026-11-20 | A fix: the cloud judge counted them as people. |
| The clip under an alert is the part about it | 2026-11-19 | Should simply work. |
| The whole clip an early alert promised always arrives | 2026-11-18 | A fix. |
| An alert's text goes first; frames and clip follow | 2026-11-17 | A fix: uploads held the text back for minutes. |
| No tool transcript, raw error or dead link in a message | 2026-11-17 | A fix. |
| Long clips judged in windows around the person | 2026-11-17 | An internal improvement to the judge. |
| A woken stream is never dropped | 2026-11-17 | A fix. |
| A Telegram outage loses neither alerts nor the digest | 2026-11-16 | Should simply work. |
| The merge pass for identities; the sharpest moment of each face | 2026-11-15 | Internal quality of the identities feature. |
| The camera's clock for clips, stream health, frames picked by packet | 2026-11-15 | A fix: stalls looked like lingering. |
| Where the time went, in `/status` | 2026-11-15 | Diagnostics. |

## Sources and limits of this review

- Checked on 2026-11-20 from public pages only: product docs, release notes, GitHub
  issues and discussions, the Home Assistant community forum, vendor forums and Hacker
  News. Engagement numbers are as shown that day.
- **Reddit could not be read** by the tools used for this review, so no subreddit is
  cited. Check r/frigate_nvr, r/homeassistant, r/selfhosted and r/homesecurity by hand at
  the next review. IPCamTalk pages refused automated reading; its links are from search
  results.
- Announced but not confirmed as shipping on the review date: Reolink's AI Box with
  prompt-based alerts, eufy's EdgeAgent and MindBase.
- "Ollie" was on the list of AI-camera startups to check; no camera product by that name
  was found. Name the company at the next review.
- Not checked closely: Blue Iris's own documentation (its manual could not be fetched),
  Lumana's mechanisms (its site claims continuous learning without saying how).
