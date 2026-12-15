# Architecture Decision Records

Significant, hard-to-reverse choices are recorded here — context, decision, consequences —
so future contributors inherit the *why*, not just the *what*.

Rules: ADRs are immutable once **accepted**; changing course means a new ADR that supersedes
the old one (both stay). New ADRs land as PRs with a comment window. Template:
[template.md](template.md).

| # | Decision | Status |
|---|---|---|
| [0001](0001-runtime-and-languages.md) | Python core + go2rtc sidecar + TypeScript web (hybrid runtime) | accepted |
| [0002](0002-stream-gateway-go2rtc.md) | go2rtc as the stream gateway — integrate, don't reimplement | superseded by 0009 |
| [0003](0003-cascaded-inference.md) | Cascaded inference (T0–T4) as the core AI architecture | accepted, amended by 0009 (T0-T2 delegated to Frigate) |
| [0004](0004-storage-format.md) | Codec-copy fMP4 segments + SQLite index | superseded by 0009 |
| [0005](0005-plugin-model.md) | Plugins: Python entry points + sidecar bridges | superseded by 0009 for camera adapters |
| [0006](0006-license.md) | Apache-2.0 + DCO; no AGPL dependencies in default install | accepted |
| [0007](0007-web-stack.md) | React + Vite + TypeScript; WebRTC/MSE live via go2rtc | accepted |
| [0008](0008-database.md) | SQLite (WAL) + sqlite-vec + FTS5; Postgres deferred | accepted |
| [0009](0009-intent-layer-over-frigate.md) | Intent layer over Frigate; NVR core frozen at tag `nvr-core` | accepted; amended by 0026 |
| [0010](0010-clip-folders.md) | Clip folders as an incident source; `vidette collect` for wake-on-motion cameras | accepted, amends 0009; amended by 0011 and 0013 |
| [0011](0011-continuous-collect.md) | `vidette collect --continuous`: a bounded ring and a motion gate, still a dataset tool | accepted, amends 0010 |
| [0012](0012-known-people.md) | Known people: local face recognition (YuNet + SFace) that informs the judge | accepted, amends the roadmap's face-recognition scope; amended by 0013, 0014, 0029, 0034 and 0037 |
| [0013](0013-telegram-bot.md) | A Telegram bot with feedback buttons; policy levels decide who wakes | accepted, amends 0010 and 0012; amended by 0020, 0033, 0034 and 0037 |
| [0014](0014-anonymous-identities.md) | Anonymous identities: unknown faces that come back, counted for the judge | accepted, amends 0012 and principle 4; amended by 0016 and 0034 |
| [0015](0015-truthful-timing-and-early-verdicts.md) | The camera's clock for clips, frames by packet, an early verdict per recording | accepted, amends 0010 and 0013; amended by 0043 |
| [0016](0016-every-face-reversible-decisions.md) | Every face gets an identity, its sharpest moment, and decisions that can be taken back | accepted, amends 0014; amended by 0034 |
| [0017](0017-subject-frames-other-cameras-and-questions.md) | Alerts that show their subject and can be argued with, the other cameras at that moment, and questions in plain words | accepted; amended by 0019, 0038, 0044, 0045 and 0046 |
| [0018](0018-identity-merge-pass.md) | A merge pass joins identities that are certainly one person, audited and reversible | accepted, amends 0014 and 0016 |
| [0019](0019-deep-analysis.md) | Deep analysis: a second look at the day's clips, on one shared slot, inside serve | accepted, amends 0013 and 0017; amended by 0021 |
| [0020](0020-calibration-from-marks.md) | Calibration: 👍/👎 move a scenario on a camera a step quieter, never past a floor | accepted, amends 0013; amended by 0033 |
| [0021](0021-pre-filter-before-the-judge.md) | A pre-filter before the live judge: a local detector decides what waits for the model | accepted, amends 0019; amended by 0022 and 0026 |
| [0022](0022-incidents-across-cameras.md) | Incidents across cameras: nothing woken is dropped, long clips are judged around the person, an alert names the other cameras | accepted, amends 0011, 0013, 0014, 0017 and 0021; amended by 0023, 0038 and 0048 |
| [0023](0023-same-person-by-look-needs-a-person-and-a-second-opinion.md) | "Probably the same person" by clothes needs two sure people, a plausible gap and the model's yes | accepted, amends 0022 |
| [0024](0024-camera-onboard-ai-as-evidence.md) | A camera's own detector is evidence for the pre-filter, never a verdict | accepted, amends 0021 |
| [0025](0025-cameras-managed-from-the-web-app.md) | Cameras added from the web app; the server supervises their recorders | proposed |
| [0026](0026-cloud-judge-for-candidates.md) | Local filters, a cloud model judges the candidates | accepted, amends 0009 and 0021; amended by 0027, 0028 and 0029 |
| [0027](0027-two-judges-who-decides.md) | Two judges: who judges which clip, and who decides when they disagree | accepted, amends 0026 |
| [0028](0028-a-daily-cap-that-asks.md) | The cloud's daily cap can ask the owner instead of stopping | accepted, amends 0026; amended by 0044 |
| [0029](0029-cloud-judge-may-know-the-household.md) | Opt-in: the cloud judge may know the household's names and faces | accepted, amends 0012 and 0026; amended by 0030, 0032 and 0044 |
| [0030](0030-reference-photos-before-the-scene.md) | Reference photos come before the scene, each labelled; a late opinion never alerts with `decides: cloud` | accepted, amends 0029; amended by 0032 |
| [0031](0031-a-new-clip-beats-an-old-one-nobody-needs.md) | Pruning: a new clip beats an old one nobody needs; faces keep their video within a quarter of the cap | accepted; amended by 0040 |
| [0032](0032-the-household-s-own-vehicles.md) | The household's own vehicles: the judges know them, and a policy rule says who may touch them | accepted, amends 0029 and 0030; amended by 0038 |
| [0033](0033-useful-or-not-and-what-it-teaches.md) | Useful or not, and what it teaches: examples for the judges, a digest at most, rules on a tap | accepted, amends 0013 and 0020 |
| [0034](0034-one-person-one-identity-per-clip.md) | One person, one identity per clip: faces follow the person's track, and a face too small to recognise again starts no identity | accepted, amends 0012, 0013, 0014 and 0016 |
| [0035](0035-rings-in-ram-an-encrypted-archive-and-vacation.md) | The rings live in RAM, the clips go to an encrypted archive, and vacation keeps everything | accepted, amends 0011 and 0031; amended by 0039, 0040 and 0046 |
| [0036](0036-a-candidate-waits-for-nothing-it-does-not-need.md) | A candidate waits for nothing it does not need: two lanes, the video decoder, room in the local slot | accepted, amends 0021, 0022 and 0027 |
| [0037](0037-only-the-household-in-view.md) | Only the household in view: `known_people: quiet` sends an alert of any level to the digest when the face check is sure | accepted, amends 0012 and 0013 |
| [0038](0038-our-car-needs-someone-at-it.md) | Our car needs someone at it, and the act that matters gets judged and shown | accepted, amends 0017, 0022 and 0032; amended by 0045 |
| [0039](0039-archive-before-the-folder-is-full.md) | The archive runs before a folder is full, and makes room with what it copied | accepted, amends 0035; amended by 0040 |
| [0040](0040-a-copy-lets-a-clip-near-an-alert-go.md) | A copy in the archive lets a clip near an alert go here, and the bot brings it back | accepted, amends 0031, 0035 and 0039 |
| [0041](0041-a-near-miss-at-our-car-and-what-the-frames-show.md) | A near miss at our car, and only what the frames show | accepted, amends 0032 and 0038; amended by 0045 |
| [0042](0042-a-second-look-before-an-alert.md) | A stronger model looks again before an alert goes out | accepted, amends 0026 and 0027 |
| [0043](0043-a-clip-whose-end-does-not-decode-keeps-its-last-frame.md) | A clip whose end does not decode keeps its last frame | accepted, amends 0015 |
| [0044](0044-claude-answers-the-chat.md) | Claude answers the chat, and the local model when it cannot | accepted, amends 0017, 0028 and 0029 |
| [0045](0045-an-early-alert-about-a-car-waits-for-its-clip.md) | An early alert about a car waits for its whole clip | accepted, amends 0017, 0038 and 0041 |
| [0046](0046-sound-and-the-whole-stay.md) | Clips keep the camera's sound, and the bot sends a person's whole stay as one video | accepted, amends 0017 and 0035; amended by 0049 |
| [0047](0047-the-alarm-from-the-bot.md) | The alarm: the cameras' sirens and spotlights from the bot, on until switched off | accepted |
| [0048](0048-incident-mode-keeps-the-minute-before.md) | Incident mode keeps the minute before the alert, out of the rings | accepted, amends 0022 |
| [0049](0049-sound-before-the-picture.md) | A recording whose sound came before its picture keeps the picture alone | accepted, amends 0046; amended by 0050 |
| [0050](0050-a-base-stations-ring-keeps-the-picture-alone.md) | A base station's camera records its picture alone in continuous mode | accepted, amends 0046 and 0049 |
| [0051](0051-a-person-standing-still-is-watched-from-the-ring.md) | A person who stands still is watched from the ring, kept on video and judged as a stay | accepted, amends 0011; supplements 0022, 0046 and 0048 |
