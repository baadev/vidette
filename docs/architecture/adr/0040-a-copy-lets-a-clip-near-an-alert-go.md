# ADR-0040: A copy in the archive lets a clip near an alert go here, and the bot brings it back

- **Status:** accepted, amends 0031, 0035 and 0039
- **Date:** 2026-11-23

## Context

ADR-0039 runs the archive before a folder is full. It left one decision open: a folder
full of clips that something keeps stays full. On a test deployment the street camera's
cap held, on 22.11, 25.3 of 30 GB of clips kept only for being near an alert. On 23.11,
from 08:47 to about 11:00, that camera lost 117 motion clips with "nothing left to prune",
although early runs had copied most of those kept clips to the archive. Its cap was raised
from 30 to 34 GB by hand to stop the losses.

Measured on 23.11 at 11:55, before this change:

| Camera | Near an alert | With a verified copy and older than a day | Faces, same |
|---|---:|---:|---:|
| street | 27.5 GB (1 656 clips) | 13.5 GB | 1.2 GB of video |
| front door | 16.5 GB (1 307 clips) | 7.8 GB | 0.7 GB of video |
| yard | 3.1 GB (2 141 clips) | 2.0 GB | – |

Clips near an alert are the other cameras at the moment of an alert (ADR-0017), kept with
no age limit. Most of those alerts were not useful (69 of 91 in one week). The owner
decided on 23.11: once the archive holds a clip, it does not have to be kept here.

Once a clip is gone here, the bot answered "clip not available" when asked for it.

## Decision

1. **A verified copy older than `keep_local` lets a kept clip go here**, for two of the
   reasons that keep clips (ADR-0031):
   - **near an alert:** the whole clip may go;
   - **faces:** only its video may go. The face report (in the sidecar, which a face
     decision is taken back from), the key frames and the face crops stay, as for a
     clip past the faces' share of the cap.

   "Verified" means the copy's SHA-256 matched on the archive's configured target, and
   its day folder was still there at the last run (the manifest forgets the others).
   The rule holds for the collector's pruner, for `keep_local` and for early runs. It
   does not hold on vacation, nor with `keep_local: forever`. The collector reads the
   archive's target and `keep_local` from serve's config, as it reads the database's
   place. An archive section it cannot read lets nothing more go.
2. **Alerts and marks, and labelled clips, stay here whatever the archive holds.**
   - An alert's clip is what the alert message shows: its 🎞 button, its answers and
     labels, and the deep analysis all read it from the clip folder. These clips are
     few (1.6 GB on the street camera after a week).
   - Labelled clips are the evaluation datasets (`vidette eval` reads them from the
     folder).
   - Key frames of any clip are never deleted by this rule.
3. **The bot brings a clip back from the archive when it is asked for one that is gone.**
   This covers the 🎞 whole-clip button, the other cameras of an alert, and a video asked
   for in plain words (the assistant's `send_clips`).
   - The bot reads the clip's object from the archive's target over the connection the
     archive uses, checks it against the SHA-256 recorded when it was sent, decrypts it
     with `archive.identity_file` and unpacks it into
     `<storage.media_dir>/restored/<camera>/` with the dataset's layout.
   - It says "📦 Getting the clip from the archive…" while it waits. It sends the clip
     like any other: a copy encoded again to fit Telegram's limit when needed, never a
     link (the link serves the clip from the folder).
   - A restored clip stays a day, then goes.
   - Restored clips never enter a clip folder: nothing judges them again, and no
     collector counts them.
   - For a window, at most four clips of a camera are read back. A clip counts when its
     stamp falls up to 130 s before the window.
   - When the archive's machine cannot be reached, the bot says so in one line ("the
     archive's machine has to be on and online"). The error goes without the target's
     address.

## Consequences

- On the test deployment this frees about 15 GB on the street camera, 8 GB on the front
  door and 2 GB in the yard at once. After that, a clip near an alert stays about a day
  here and `keep_days` (7) on the archive's target. Its key frames stay with it here.
- A clip near an alert older than `keep_days` that was never copied (on the test
  deployment, from before the archive existed) stays here, kept as before.
- Asking for an old clip now costs a read over the network: about a clip's size (20 to
  60 MB on a 4K camera) at the speed of the archive machine's uplink, seconds to a minute.
  The clip then stays a day under `media/restored`, outside the collectors' caps. Many
  requests in a day are bounded only by the disk's free space, so watch it.
- Deep analysis of a queued event whose clip went skips it, as for any pruned clip.
- Budgets:
  - **Storage:** less here, by the size of a day's clips near an alert, each day.
  - **Compute:** a restore is one decryption and one unpack, seconds of CPU.
  - **Latency:** none on the live path. A request for a gone clip waits for the network.
- Tripwires:
  - The owner asks for clips older than a day often enough that waiting annoys him:
    keep them longer here (`keep_local`), not the rule.
  - A restored clip is ever judged or counted against a cap: the restore folder has
    leaked into a clip folder.

## Alternatives considered

- **Let alerts and marks go too:** the alert messages' buttons, answers and labels read
  the clip from the folder, and the deep analysis looks at it. Restoring all of that from
  the archive is more change than the 1.6 GB they take.
- **Restore into the clip folder:** the folder's watcher would take the clip for a new
  one and judge it again, and the collector would count it against its cap.
- **Shorter windows near an alert:** fewer clips kept, but still kept forever, and it
  changes what the other cameras show.
- **A higher cap:** the disk has about 13 GB free.
