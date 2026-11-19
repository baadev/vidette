# ADR-0023: "Probably the same person" by clothes needs two sure people, a plausible gap and the model's yes

- **Status:** accepted, amends 0022 (when the clothing cue may link an alert to another
  camera's event)
- **Date:** 2026-11-19

## Context

On a test deployment an alert said a person on the yard stairs was "probably the same
person" as a passer-by on another camera four minutes earlier (clothes similarity 0.974).
The yard clip showed an animal: the pre-filter's detector had scored it 0.476 as a person
(0.602 at best on the dense track), the judge counted one person, and the person was
marked a false alarm. The other clip's judge had said `passer_by`: someone walking past,
and a courier riding by.

Three things let it through, each reasonable alone:

1. **The clothing cue never asked whether there was a person.** Any detector box was
   cropped; a 0.48 box around an animal has "clothes" too, and two dark crops look alike.
2. **The time window was the clip's, not the person's.** An event is a candidate when its
   clip overlaps `link_within` (3 min) of the alert; the other camera's clip had run on for
   118 s after its person, who had been seen 260.8 s before the alert's. The camera's lag
   (`cross_camera.lag_up_to`, 2 min there) did not widen it, but a naive "gap minus lag"
   would have: a late camera stamps its moments after they happened, so its person was
   really 260 to 380 s before, never closer.
3. **Nothing but colours decided.** The cue is weak by design (ADR-0022: the same person
   0.91, other people up to 0.89 the same evening); nothing checked it.

## Decision

The `look` evidence (opt-in `incident.look`) is given only when all of these hold;
otherwise the link stays `time`, with the reason kept on it (`check`):

- **Both events surely had a person.** The pre-filter's detector scored a person at least
  `incident.look_min_person` (0.65), or the judge, not abstaining, counted one *and* a
  detector box reached that score. A judge's count alone vouches for someone in the frames,
  not for the box the clothes are read from. The clothes come only from boxes that sure,
  at least `incident.look_min_box_px` (96) tall on the frame they are read from. An alert
  whose own person is unsure links nothing by clothes.
- **The judge did not say the other event's person walked past** (`passer_by`). A person
  the judge let pass for another reason (at a parked car) can still be the one who alerted
  a minute later; that is ADR-0022's motivating case and why `reopened` exists.
- **The two people were at most `link_within` apart**, counting a late camera's lag only
  the way it can go: its real moment lies between its stamp minus the lag and the stamp.
- **The judge's model says "yes".** It gets the two best person crops (the largest sure
  box of each, with room around it, at most 512 px) and one question: the same person,
  yes, no or unsure. Only "yes" keeps `look`; "no", "unsure", an error, no model or no
  answer within `incident.look_confirm_timeout` (90 s) leave `time`. At most three are
  asked per alert, the most alike first. It is the judge's own endpoint, budget and shared
  slot (a live caller). The crops are not stored; the answer is.

A `time` link says "someone was there around then", never anything about the same person.
The alert does not wait for the model: its text goes out after at most 8 s as before, and
is edited when the links are in; the same person's frame and clip then follow.

## Consequences

- On the stored alerts of that deployment (five alerts that had `look` links), none would
  have claimed the same person now; one would have asked the model. The clothing cue says
  less, and says it only when the model agrees.
- Compute: no change for most alerts; the cue's frames are extracted only after the cheap
  checks pass. Model calls: up to three more per alert with `look` on, usually none.
  Latency: a `look` link arrives with the model's answer (tens of seconds on a shared
  local server), after the alert's text, never before it.
- The threshold 0.65 is a cut from a handful of reviewed alerts (animals at 0.602 and
  0.633, people mostly above 0.8, one at 0.577), not a `vidette eval` result.
- The model now compares two people's crops. That is still the narrow use ADR-0022 allows
  (only to say "probably the same person" next to an alert, opt-in, nothing stored but the
  answer), and the prompt asks only about what is visible, never gender, age or ethnicity.
- **Tripwires:** if the model says "yes" to pairs people mark as different, drop `look`
  rather than lowering the bars; if the confirmation is wanted for anything but the line
  next to an alert, stop (ADR-0022's tripwire).

## Alternatives considered

- Only raising `look_threshold`: the animal scored 0.974; colours cannot tell.
- Ignoring every event the judge dismissed: safe, but it removes exactly the case the cue
  exists for (judged ordinary on one camera, alerting on the next).
- Trusting the judge's person count alone: the judge counted the animal as a person.
- Comparing on the alert path before the text: the model takes tens of seconds; an alert
  never waits for a link.
