# ADR-0039: The archive runs before a folder is full, and makes room with what it copied

- **Status:** accepted, amends 0035; amended by 0040
- **Date:** 2026-11-22

## Context

The archive (ADR-0035) runs once a night in `archive.window`. Each run copies what is in
the clip folders, then deletes here, under `keep_local`, the clips with a verified copy
that nothing else keeps. Between two nights the collectors' caps decide alone: past 95 %
of `--max-size` the pruner deletes the oldest clips nothing keeps, copied ones first
(ADR-0031), and below `--min-free` free on the disk every collector stops recording;
pruning never runs for the disk.

On a test deployment a 4K street camera writes about 26 GB of clips a day into a 30 GB
cap, the front door about 19 GB into 22 GB, the yard about 1.4 GB into 8 GB, on a disk with
12 to 16 GB free over a 10 GB floor. Two things went wrong:

- **The archive copied only what was left at night.** The street folder sits at its cap
  all day, so the pruner deletes its loose clips about an hour after they are recorded,
  before any copy. The 22.11 night run copied 561 clips (6.1 GB) of a day of about 46 GB
  across the three cameras.
- **The cap filled with clips the pruner may not take.** On 21.11 from 18:00 and on 22.11
  from 22:26 the street folder reached its cap with "nothing left to prune": 228 and
  10 motion clips were not kept, and a clip that is not kept is never judged. The owner had
  a manual run started both times and asked for it to happen before the cap is reached.

Measured at 23:00 on 22.11, what filled the street folder's 30 GB:

| Kept because | Clips | GB | Of these with a verified copy |
|---|---:|---:|---:|
| near an alert (the moment of an alert on any camera) | 1 540 | 25.3 | 12.3 GB |
| an alert or a mark | 70 | 1.6 | 1.2 GB |
| faces (within their quarter of the cap) | 97 | 1.5 | 1.1 GB |
| labelled | 35 | 0.4 | 0.3 GB |
| younger than an hour | 32 | 0.9 | none |
| nothing | 3 | 0.1 | none |

The front door's 20.1 GB held 15.1 GB near an alert. ADR-0031 and ADR-0035 (§6) keep such
clips here whether or not they have a copy. Copying sooner cannot free those bytes.

## Decision

1. **`vidette serve` calls an early run when a folder needs one** (`archive.early`, on
   by default with the archive). The worker's loop already looks every minute. It now
   also measures each folder the archive copies, and it runs at once, any time of day,
   when one of them:
   - holds `high_water` (80 %) of its collector's `--max-size`;
   - is on a disk with less than its collector's `--min-free` plus `disk_margin` (5 GB)
     free;
   - lost a motion clip since the last run started (its collector's `not_kept_at`). This
     is the last resort, for a collector that does not say its cap.
2. **The collector says its limits, serve measures.** The collector's state file
   (`.vidette/collect-state.json`) gets `limits`: `max_size_bytes`, `min_free_bytes` and
   `prune_min_age_s`. Serve measures the folder's size itself (the walk the collector
   makes, without the ring), and its disk's free space, so the numbers are current, also
   right after a run made room. A collector started before this change does not say its
   cap: only the disk and lost clips can call a run for it.
3. **One run at a time, spaced.**
   - An early run starts at most every `every` (30 min), counted from the last run's
     start, whoever started it: the night, an early run or `vidette archive sync`.
   - The folders are not even measured while another run holds the lock. A run that
     finds the lock taken does nothing and leaves the state file to the run in progress.
     Before, it overwrote that run's state with "another archive run is in progress".
   - An early run ignores the window. It copies at `bandwidth`, and on vacation at
     ADR-0035's rates.
4. **Clips the pruner takes next go first.** On an early run, the clips that nothing keeps
   in the folders that called it are copied first, oldest first. Then everything else
   follows, oldest first across cameras, as at night. So the pruner, which deletes copied
   clips first, finds them already copied.
5. **After the copy, room is made with copies only.** First `keep_local` runs, as on
   every run: copies older than a day that nothing keeps go. Then, for each folder that
   called the run for its size, measured again, more such copies go, oldest first, until
   the folder is down to `low_water` (70 %) of its cap. For each disk that called it, they
   go until the disk has its floor plus twice the margin free, oldest first across the
   folders on that disk. What goes here is younger than `keep_local`: `keep_local` gives
   way only by as much room as is needed. Never deleted:
   - a clip without a verified copy on the configured target;
   - a clip anything keeps (labels, alerts and marks, the moment of an alert, faces within
     their share). A clip kept only for its faces past the share gives up its video, as
     with `--prune-oldest`;
   - a clip younger than the collector's `--prune-min-age` (1 h), the live verdict's time.

   On vacation, and with `keep_local: forever`, only the disk is relieved: a disk at its
   floor stops every camera, while a full folder still has its own pruner, which takes
   copies first. A run that cannot
   reach its target deletes nothing here, as before.
6. **A failing archive is said once a day.** As before, every failed run (an error, or
   three failures in a row) is logged and becomes one `archive.failed` system event.
   Now the bot also sends one line to the owner about it, at most once a local day. It
   goes to the first allowed chat, in the alerts topic, without a sound: the path of the
   paid model's daily question (ADR-0028). The day it was sent is kept next to the
   database (`archive-told.json`), so a restart does not send it again.
7. **/status says when the last run was early**: "🗄 Archive: last copy 14:32 (early:
   Street), 120 clips, 1.2 GB, 0.9 GB freed here". `vidette archive check` prints what
   calls an early run now. `vidette archive sync --early` runs one by hand, if a folder
   calls for it.

## Consequences

- The archive gets each clip within about `every` plus `settle` (30 + 30 min) of its
  recording, before the pruner can take it, instead of what is left at 01:00.
- **An early run frees nothing where the cap is full of clips something keeps.** On the
  test deployment's street camera that is 25 of the 30 GB, near an alert, kept with no age
  limit, growing by 5 to 14 GB a day. There the folder still reaches its cap and clips
  are still not kept. Only their copies are new. Fixing it is a decision about what keeps
  a clip here once it has a copy (for example: a clip kept only for being near an alert,
  with a verified copy and older than `keep_local`, may go under pressure). That changes
  what ADR-0031 and ADR-0035 promise, so it is the owner's decision and is not taken here.
  *Update 2026-11-23: the owner decided. A clip kept only near an alert (and the video of
  one kept for faces) may go here once it has a verified copy and is older than
  `keep_local`; alerts, marks and labelled clips stay
  ([ADR-0040](0040-a-copy-lets-a-clip-near-an-alert-go.md)).*
- A folder that stays over its high water (all three on the test deployment) gets an
  early run every 30 minutes all day. Most of them copy the last half hour and delete
  little.
- Budgets:
  - **Compute:** once `every` has passed, one walk of each folder a minute (0.08 to
    0.24 s each on the test deployment, about 0.4 s a minute for three), plus an early run
    every 30 minutes while a folder stays over its high water (an SSH session, a `du` over
    the target, reading what keeps clips, the copy).
  - **Network:** the day's clips go during the day, at `bandwidth` (3 MB/s), sharing the
    uplink with the cloud judge: about 2 GB an hour on the test deployment, about a fifth
    of each hour.
  - **Storage:** less here: copies go sooner, down to the low water, never more than the
    need.
  - **Latency:** none on the live path (the run is in its own thread). The shared uplink
    is the risk.
- Collectors must be restarted once to write their `limits`. Until then, only the disk
  and lost clips call a run for them.
- Tripwires:
  - The cloud judge's verdict times grow while day runs copy: give early runs their own,
    lower rate.
  - Early runs keep finding nothing to delete in a folder that stays at its cap: what
    keeps clips there has to change (see above), not the archive.

## Alternatives considered

- **A launchd job running `vidette archive sync` every few minutes:** a second scheduler
  next to serve's. The lock keeps the two from overlapping, but they would decide apart,
  and the job cannot tell the owner through the bot.
- **The collector starting the run:** each collector would need the archive's config and
  key, one per camera, racing each other. Serve already owns the archive, its lock and the
  bot.
- **The caps in serve's config:** a second copy of every collector's flags, which drifts
  apart as soon as one is changed.
- **Higher caps:** the disk has about 15 GB free. A higher cap trades a full folder for a
  full disk, and a full disk stops every camera.
- **Deleting kept clips that have a copy:** this alone would free the street folder. It is
  the open decision above, not an archive setting.
