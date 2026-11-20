# Launch kit (drafts)

> **Status: drafts. Nothing here has been posted anywhere.** These texts are prepared for
> the maintainer to edit and post by hand, when the checklist below is done. They describe
> the `v0.2` line as the repository documents it; if the repository changes, the drafts
> change first.

| File | For |
|---|---|
| [feature-ledger.md](feature-ledger.md) | What to lead with: every user-facing feature, how rare it is, who asked for it, its tier |
| [show-hn.md](show-hn.md) | Hacker News, "Show HN" |
| [reddit-selfhosted.md](reddit-selfhosted.md) | r/selfhosted |
| [reddit-homeassistant.md](reddit-homeassistant.md) | r/homeassistant |
| [short-announcement.md](short-announcement.md) | X and a Telegram channel |
| [demo-video-script.md](demo-video-script.md) | A 60-second demo video, staged material only |

## Rules for every text

- **Lead with the headline tier of the [feature ledger](feature-ledger.md)**, in its
  order: alerts you can answer, answers that change what wakes you within a floor, the
  meter, the cloud only where it pays. `list` features go in the body; `silent` ones
  (cameras in the web app, the setup checklist, fixes) stay out. Plain-language rules
  are what Vidette is, not what makes it rare: say so before a commenter does.
- **Honest status first.** v0.2 is a development line with no published images, running
  on one test deployment. Say so in the first screen of every post.
- **No number without its source.** The only accuracy figures that exist are in
  [docs/eval.md](../eval.md#first-numbers-on-a-test-deployment): 32 reviewed clips, 3 of
  which should alert; live judge precision 0.17 (95 % CI 0.05 to 0.45), recall 0.67
  (0.21 to 0.94). Quote them with the set size, or quote none. Latency: one verdict took
  51 to 115 s on a 27B model shared with other work
  ([docs/telegram.md](../telegram.md#measured-in-testing)).
- **Fair to others.** Frigate is the recorder Vidette sits on top of, and it is very
  good. Do not say what another project cannot do unless you checked it that week.
- **No real material.** No footage, frames, faces, plates, names, addresses, chat ids or
  network details from any real home, in text, screenshots or video. Staged or synthetic
  only, and labelled as such.
- **No hype words.** No "revolutionary", "game-changing", "the first", "smart". Describe
  what it does and what it does not.
- **Answer every comment yourself**, including the unkind ones, and fix what they find.

## Pre-launch checklist

Repository:

- [ ] `v0.2` is green in CI and `make privacy` passes
- [ ] The README quickstart was run from a fresh clone on a clean machine, both paths
      (no camera, and one camera)
- [ ] The three screenshots under `docs/assets/screens/` exist, come from a staged setup
      with synthetic cameras, and show no real address, name or picture
- [ ] README status block and feature table match [ROADMAP.md](../../ROADMAP.md)
- [ ] The [feature ledger](feature-ledger.md) was reviewed less than a month ago, and its
      headline entries were re-checked against the other projects that week
- [ ] Decide what the posts link to: the `v0.2` branch as it is, or a tagged v0.2.0 with
      images ([draft notes](../releases/v0.2.0.md)). If there is no release, every post
      says "run it from a checkout"
- [ ] Issue templates render on GitHub (New issue shows three forms)
- [ ] Repository description, topics and social preview image are set; the preview image
      is a drawn illustration
- [ ] `SECURITY.md` reporting path works (private advisories enabled)

Content:

- [ ] Every draft was re-read against the README on the day of posting
- [ ] Every number in a draft is in `docs/` with its dataset size
- [ ] The demo video uses only staged or synthetic clips; nobody in it is a real
      bystander; no screen shows a real chat id, token or address
- [ ] A person who has never seen the project read the Show HN text and could say what
      Vidette does in one sentence

Posting:

- [ ] One community per day, not all at once: questions in each deserve answers
- [ ] Each subreddit's rules on self-promotion were read that day; r/selfhosted and
      r/homeassistant both have them, and they change
- [ ] The maintainer is free for the next several hours after each post
- [ ] Known weak points have honest answers ready: accuracy is not measured at scale;
      a shared local model is slow; face recognition on small faces often fails; there
      is no mobile app, only Telegram and the web app; a cloud judge, when turned on,
      sends frames of the clips with a person to a vendor and costs money (estimate in
      [cloud-judge.md](../cloud-judge.md#what-it-costs)); Agent DVR and Frigate already
      cover parts of what we lead with (the ledger says which)

## After launch

- Turn every repeated question into a docs fix or an FAQ entry.
- When a commenter names a project that already does a headline feature, check it and
  update the ledger's entry and tier the same day.
- Camera reports go through the
  [camera compatibility form](https://github.com/baadev/vidette/issues/new/choose).
- Do not edit a post to hide a mistake; add a correction.
