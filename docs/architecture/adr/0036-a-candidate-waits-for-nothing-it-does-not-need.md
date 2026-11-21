# ADR-0036: A candidate waits for nothing it does not need: two lanes, the video decoder, room in the local slot

- **Status:** accepted, amends 0021 (what the pre-filter costs), 0022 (how windows are
  judged) and 0027 (the judge loop)
- **Date:** 2026-11-21

## Context

The quality gate for a deployment someone pays for is a verdict within 30 s of the event
and at most one false alert a day. On a test deployment (three cameras, two of them 4K
H.265, one 1080p; an M1 Pro running `vidette serve` and the collectors; the local model on
a shared llama.cpp server; Claude judging the clips with people, ADR-0027 `compare` with
`decides: cloud`), the verdict on a clip with a person came 67 s after the motion started
at the median and 190 s at the 90th percentile (447 clips, 20 Nov, 14:05 to 23:49). Where
that time went, from the stage times every event keeps (`intent.timeline`) and the
service log:

| Stage (cloud verdicts, whole clip) | p50 | p90 |
|---|---|---|
| The clip still recording: motion start to clip closed | 19 s | 40 s |
| Clip folder pick-up | 1 s | 2 s |
| Pre-filter, including the wait for the previous clip's look | 7 s | 20 s |
| Waiting for the judge loop | 20 s | 118 s |
| Judging: frames, face check, windows, Claude (2 s a call) | 11 s | 28 s |
| Telegram text after the verdict | 0.5 s | 5 s |

Three findings:

1. **The cloud's verdict waited for the local model after all.** ADR-0027 made the local
   model's second opinion wait in a loop of its own, but every *first* verdict still went
   through one judge loop, one clip at a time. Clips without a candidate (moving cars,
   motion with nobody seen, incident mode) are judged by the local model there: 41 to
   61 s each, about 370 of them in those ten hours. A person's clip that arrived during
   one waited for it.
2. **The preparation was CPU decoding of 4K H.265.** Replayed on eight stored clips: the
   pre-filter's look 6.1 s (median), the judge's own frames 2.7 s (the same clip's
   thumbnails decoded a second time, then four seeks one after another), the face
   check's frames 7.0 s, a long clip's person track 10.7 s. The machine's video decoder
   was used only by the collectors' motion branch.
3. **The local model's slot was too full to answer.** Its slot holds 2048 tokens for the
   prompt and the answer together; prompts were 1817 to 1943 tokens, and a Russian
   description did not fit in what was left: 34 of about 800 local answers (4 %) were cut
   off mid-JSON and became abstentions after 35 s each. The 400 refusals of larger
   prompts (a retry with smaller frames, ADR-0015) had become rare after the vehicles
   line was shortened.

## Decision

- **Two lanes.** With two judges (`mode: cloud` or `compare`, unless `decides: local`, where
  the local verdict is awaited anyway) the verdict worker runs its judge loop twice: the
  *cloud* lane takes the clips the pre-filter made candidates, the *local* lane every other
  clip, each newest first by the pre-filter's rank as before. A candidate waits only for
  other candidates. One event is never judged in both at once: an early window and its
  whole clip share a key, and the second waits for the first, as before. With one judge
  there is one lane, unchanged.
- **The face check takes turns.** It assigns anonymous identities (ADR-0014): two checks
  at once could each start an identity for the same stranger. It runs one clip at a time,
  as before; when both lanes wait for it, the cloud lane's clip goes first.
- **A cloud model sees a long clip's windows side by side.** ADR-0022 judges a long clip
  in windows around the person, one call each, in turn, stopping at a window that wakes
  for anyone. Calls to a cloud model are now sent together and weighed in the same order,
  so the decision is the same; every call made is counted in the verdict's calls and
  cost. A local model's windows stay in turn: its slot takes one call at a time anyway.
- **Clips are read with the machine's video decoder.** Every ffmpeg command that decodes a
  clip passes `-hwaccel` (VideoToolbox on macOS; `VIDETTE_HWACCEL` names another, or
  `none`). A command that fails with it runs again on the CPU; three failures in a row
  turn it off until the next start, with a warning. Frames of one clip are extracted four
  at a time (each seek decodes from its own key frame), and a clip's probe, packets and
  activity map are kept (32 clips), so the judge does not decode again what the
  pre-filter decoded a moment before.
- **The local slot keeps room for the answer.** The client reports what the server said
  about the slot: the prompt's tokens (on every answer, on a refusal, on a cut-off
  answer) and the slot's size (in a refusal; from a cut-off answer that stopped before
  `max_output_tokens`). The judge keeps, per camera, the last prompt measured, estimates
  the next one from it (the text's length apart, and the frames' sizes apart, a token per
  32×32 pixels), and sends the largest frames that leave 220 tokens free. When even
  384-px frames would not, the least valuable text goes first: the other cameras' hint
  and the household's examples; never the policy or a rule. A refusal or a cut-off
  answer is asked once more at the size that fits. Until it has measured anything, the
  configured size is sent, as before.
- **Every stage is timed.** The timeline adds `prefilter_started`, `prefilter_finished`,
  `judge_prepared` (frames, faces, windows ready) and `judge_answered` (the model's
  verdicts in), and an early window keeps its own `early_judge_queued` (it took its whole
  clip's before).

## Consequences

- **Latency, measured on replays, simulated for the queue.** On the eight replayed clips
  (a machine also running other work): the pre-filter's look 2.9 s (from 6.1), the
  judge's frames 0.5 s (from 2.7), the face check 3.7 s (from 7.0), a 34-s clip's person
  track 7.2 s (from 10.7). Simulated on the same ten hours' arrivals (the pre-filter and
  the preparation at their replayed speed, Claude's calls at their measured 1.9 s, a lane
  of its own): the cloud's verdict on a whole clip 32 s after the motion started at the
  median and 74 s at the 90th percentile (from 67 and 190), of which 19 and 39 s are the
  clip still recording; the early window's cloud verdict 22 and 33 s (from 37 and 55).
  The live numbers come from the new timeline marks after a week.
- **Compute.** Less CPU per clip (decoding moves to the video decoder; nothing is decoded
  twice). Two lanes can prepare two clips at once, so a burst uses two cores for a while
  instead of one. The face check is still one at a time.
- **Money.** Windows asked side by side are all paid for, also after the first one wakes
  someone (it used to stop there): on the test deployment one long clip in ten has
  windows, at about $0.0005 a call.
- **The local model.** Frames made smaller only when the measured prompt would leave too
  little room; on the test deployment the configured size went from 576 to 512 px by
  hand at the same time (prompts 1679 to 1760 tokens since). Its slot and its pace are
  unchanged: the local lane is as busy as the one loop was.
- **Not changed: early windows.** On the test deployment an 8-second window agreed with
  its whole clip on 4 of 5 critical verdicts, and on 3 of 9 "person at the house" verdicts
  (the household marked most of those not useful). Alerting earlier from it on any lower
  level would add false alerts, the other half of the gate. A shorter window or a second
  window while a long event is still recording is to be measured first (judged and kept,
  never sent) before it may alert.
- **What remains above 30 s:** the clip itself. A whole clip closes 19 s (p50) and 40 s
  (p90) after the motion started; 7.5 s of that is the post-roll and the collector's
  finalising (its key frames now decode the same faster way once the collectors restart).
  Long clips with windows still take the person track (7 s).
- **Tripwires.** If the video decoder fails often (the log's "hardware decoding … failed"),
  set `VIDETTE_HWACCEL=none` and look at the ffmpeg build. If identities start
  duplicating across cameras in bursts, look at the face check's turns. If the local
  model's answers are cut off again (`did not answer with a JSON object`), raise the
  reserve.

## Alternatives considered

- **A pool of judge loops over one queue.** Simpler to write, but a pool of two would
  still put two local calls in front of a person's clip in a busy hour; lanes say which
  clip waits for which.
- **Judge every candidate on the local model's queue position, with a deadline.** That is
  ADR-0027's "wait for both", rejected there for the same reason.
- **Record the sub-stream for the judge.** It would save decoding, but the face check
  needs the main stream's pixels, and recording a second stream is the collector's
  storage budget; the video decoder gives most of the gain without it.
- **Count tokens with the server's `/tokenize`.** It counts text only; the frames are most
  of a prompt. The server counts every prompt anyway, and the last count per camera is a
  better estimate than a formula for a model the project does not ship.
- **Only lower the local frames' size.** Done by hand for the test deployment, but the
  prompt grows with stalls, people, vehicles and incidents; a measured budget follows it.
