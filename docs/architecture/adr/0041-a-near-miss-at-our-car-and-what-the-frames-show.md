# ADR-0041: A near miss at our car, and only what the frames show

- **Status:** accepted, amends 0038 (an early window with nobody counted) and 0032 (what
  `household_vehicle` asks)
- **Date:** 2026-11-23

## Context

One day the household rated one alert useful and said why: a large vehicle
squeezed past its parked car, close enough that it was unclear whether it
touched. The alert said something else: "a courier on a scooter films the house". Nobody
filmed; a scooter and a delivery bike rode past after the vehicle. The same day, three more
alerts at the car were people walking past that the judge read as "leans to the
car", and one more was a scooter "filming". The household's words: a vehicle
passing or manoeuvring very close to our parked car, or possibly touching it, is an alert
and must be described as that; people walking, cycling or riding past are not, unless
they look into a car, touch it or photograph it or the house.

Three things made the wrong alert:

1. The vehicle was in the early window (the first 12 s). The judge called it "other". Had it
   said "a vehicle touched our car" with nobody in view, ADR-0038 would have held the early
   alert for the whole clip, whose frames are chosen around people: the vehicle is in one
   of them at most.
2. The whole clip's frames centred on the scooter riders, and the policy's new "casing"
   scenario (photographing the house) primed a "filming" reading of a raised arm and a
   helmet.
3. Acts were named from a single frame: a lean, a raised phone.

A description-accuracy eval of 24 alerts of 15.11 to 23.11 (ground truth written by hand
from the clips; [ADR-0042](0042-a-second-look-before-an-alert.md)) found the cloud judge's live descriptions
correct in 10, partly right in 6 and inventing an act in 8; the same frames under this
decision's prompt and policy: 13 correct, 3 inventing.

## Decision

1. **`household_vehicle` covers a vehicle at our car**: the number of the household
   vehicle "a person touches, opens, leans into, looks inside, sits on or hits, or another
   vehicle hits or passes within touching distance of".
2. **An early window about our car wakes at once even with nobody in view.** ADR-0038's
   hold (nobody counted: the whole clip decides) does not apply when the verdict names one
   of the household's vehicles.
3. **The early moment at our car is judged again with the whole clip.** When the early
   window's alert named a household vehicle with nobody in view, its frames are judged
   first among the whole clip's windows; a level that wakes anyone there decides, with its
   own words and frames. The rest of the clip cannot overwrite the moment it was about.
4. **The judge names a person's act only from two frames or more**, and describes what
   moves, the biggest first: "a phone carried, a raised arm, a helmet or a delivery box is
   not filming, and someone walking or riding past is passing by" (the shared rules of
   the level prompt).
5. On the test deployment, the policy says it in its own words (config): `car_damage`
   includes a vehicle passing so close to one of the household's cars that they may have
   touched; `passer_by` includes cycling and riding past, couriers too; `casing` and
   `car_tampering` need the act in two frames or more.

## Consequences

- A near miss with the household's car alerts from the first seconds, and keeps its words.
  A vehicle brushing someone else's car still needs a visible hit, as before.
- One more model call for such an event (its early frames, again), a few a day at most.
- Prompt: about 70 tokens more on every call, which a local model's 2048-token slot pays
  for with slightly smaller frames (the slot budget, ADR-0036).
- The two-frame rule can miss an act seen in one frame only; the windows around a person
  usually show it twice.

## Alternatives considered

- **A stronger model for every clip.** In the eval, Sonnet 5.5 on the same 4 frames
  described 19 of 24 right and invented nothing, at about 15 times the cost of Haiku 5.5;
  on every candidate clip that is tens of dollars a day. As a second look at the cheap
  judge's alerts only it is worth measuring live.
- **More frames per call.** 8 frames over the whole clip invented nothing in the eval, but
  caught fewer of the real acts than frames centred on the person; measured in the
  pipeline before it changes.
