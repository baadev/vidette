# Demo video script, 60 seconds (draft)

> A script and shot list. Nothing is recorded or published yet. The story follows the
> headline tier of the [feature ledger](feature-ledger.md): answer an alert, watch it
> change what wakes you, see it measured.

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
- **Calibration needs four 👎.** The quieter step in shot 0:34 comes from four real 👎 on
  staged alerts of one scenario and camera, given before recording; say so in a caption
  ("after four 👎 on this kind of alert").
- No music with lyrics, no voice-over claims beyond what the screen shows. Captions carry
  the story, so it works muted.

## Shot list

| Time | Picture | Caption |
|---|---|---|
| 0:00 to 0:05 | A phone screen filling with identical "Person detected" notifications (a drawn mock-up, clearly generic, no vendor's design) | Your cameras see everything. |
| 0:05 to 0:09 | The notifications fade; one line of text is typed | Vidette tells you what happened. |
| 0:09 to 0:15 | The policy in an editor: three levels with one scenario each. The cursor rests on `door_attempt` | You write the rule in plain words. |
| 0:15 to 0:24 | Staged clip B, `front_door`: the actor stops and tries the handle. Cut to the phone: the Telegram alert arrives, with the frames, the clip and the sentence | Someone tries the door. This one wakes you, and says why. |
| 0:24 to 0:34 | A harmless staged alert (someone lingering by the gate with a phone). Tap 👎, pick "right, but not important"; the buttons shrink to one | Tell it when it should not have woken you. |
| 0:34 to 0:41 | The bot's one-line notice that this scenario on this camera now goes to the evening digest, with its Undo button; tap Undo, the line says it is back | After a few answers it gets quieter. Critical rules never do. |
| 0:41 to 0:48 | Terminal: `uv run vidette eval alerts` on the demo instance's rated alerts; the table of right alerts kept and wrong ones still firing | It measures itself on the alerts you rated. |
| 0:48 to 0:54 | Type to the bot: "Where else was this person?" The answer arrives with the `yard` clip | Ask it. |
| 0:54 to 1:00 | Title card: Vidette, the repository address, "Open source. Runs on your machine. Early: run it from a checkout." | (none) |

## Notes

- The eval shot shows whatever the demo instance produces. A staged set of a few alerts
  has wide intervals; the caption says "the alerts you rated", not "accurate".
- Cameras in the web app are on `v0.2`, but they are table stakes; they stay out of the
  video.
- End card has no accuracy claim and no comparison with other products.
- Export captions as a separate file as well, for accessibility.
