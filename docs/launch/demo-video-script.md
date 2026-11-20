# Demo video script, 60 seconds (draft)

> A script and shot list. Nothing is recorded or published yet.

## Material rules

- **Staged or synthetic only.** Every clip is acted by a person who agreed to be in a
  public video, on a set with nothing identifying in view (no house number, no street,
  no plates, no neighbours' property), or is generated footage. No footage from any
  real deployment.
- **A demo instance.** Cameras named `front_door` and `yard`. A Telegram bot and chat
  created for the demo. No real chat id, token, address or person's name on screen at
  any frame; check the browser's address bar and the terminal prompt too.
- **No invented results.** Every verdict, sentence and number on screen is what the demo
  instance produced for the staged clip. If the judge gets a staged clip wrong, either
  show that, or pick another take and do not pretend the first did not happen.
- **Real speed, labelled.** If waiting for a verdict is cut, a caption says so ("cut:
  the judge took N s on this machine", with the real N).
- No music with lyrics, no voice-over claims beyond what the screen shows. Captions carry
  the story, so it works muted.

## Shot list

| Time | Picture | Caption |
|---|---|---|
| 0:00 to 0:05 | A phone screen filling with identical "Person detected" notifications (a drawn mock-up, clearly generic, no vendor's design) | Your cameras see everything. |
| 0:05 to 0:09 | The notifications fade; one line of text is typed | Vidette tells you what happened. |
| 0:09 to 0:17 | The web app's policy, or the YAML in an editor: three levels with one scenario each. The cursor rests on `door_attempt` | You write the rule in plain words. |
| 0:17 to 0:24 | Staged clip A, `front_door`: an actor walks past without stopping. Cut to the Events page: the event, the judge's sentence, level *none* | A passer-by. Nobody is woken. |
| 0:24 to 0:34 | Staged clip B, `front_door`: the actor stops and tries the handle. Cut to the phone: the Telegram alert arrives, with the frames, the clip and the sentence | Someone tries the door. This one wakes you, and says why. |
| 0:34 to 0:40 | The alert's link line for the second camera; tap, the `yard` clip plays | The other camera, same incident. |
| 0:40 to 0:46 | Tap 👎 on a different, harmless staged alert; pick a reason; the bot's one-line reply with Undo | Tell it when it is wrong. It adjusts, and you can undo. |
| 0:46 to 0:51 | Type to the bot: "Where else was this person?" The answer arrives | Ask it. |
| 0:51 to 0:56 | Terminal: `uv run vidette eval` on the staged set, the report table with intervals | It measures itself on your clips. |
| 0:56 to 1:00 | Title card: Vidette, the repository address, "Open source. Runs on your machine. Early: run it from a checkout." | (none) |

## If cameras in the web app has landed

Replace 0:09 to 0:17 with two shots and shorten 0:46 to 0:56 by four seconds:

| Time | Picture | Caption |
|---|---|---|
| 0:09 to 0:13 | The Cameras page: add a camera, the test snapshot of the demo set appears, save | Add a camera in the browser. |
| 0:13 to 0:19 | The policy with three levels | Write the rule in plain words. |

## Notes

- The eval shot shows whatever the staged set produces. A staged set of a few clips has
  wide intervals; the caption says "your clips", not "accurate".
- End card has no accuracy claim and no comparison with other products.
- Export captions as a separate file as well, for accessibility.
