# The archive: encrypted copies of the clips elsewhere, and vacation mode

The collectors keep what fits under their caps, often about a day on a busy 4K camera.
The archive keeps more of it somewhere else: every clip, with its sidecar, key frames and
face crops, is encrypted on this machine and copied at night to another machine over SSH
or to a folder (a NAS mount, a USB disk), where it stays for `keep_days`. The other side
only ever holds ciphertext: it cannot watch the footage, and neither can anyone who takes
its disk. ([ADR-0035](architecture/adr/0035-rings-in-ram-an-encrypted-archive-and-vacation.md))

Status: ✅ copy, verify, retention on both sides, restore, imports and vacation mode,
tested against a local folder target and a fake SSH host; run against a Linux machine
over SSH on a test deployment.

```mermaid
flowchart LR
    clips["clips/&lt;id&gt;.mp4 + .json<br/>frames/&lt;id&gt;/ faces/&lt;id&gt;/"] --> tar[tar stream]
    tar --> age["age -r &lt;public key&gt;"]
    age -- "capped rate, SHA-256" --> target["&lt;target&gt;/&lt;camera&gt;/&lt;day&gt;/&lt;id&gt;.tar.age"]
    target -- "SHA-256 there = here" --> manifest[".vidette/archive.jsonl"]
```

## Setup

1. **Install [age](https://age-encryption.org)** on the machine that runs Vidette
   (`brew install age`, `apt install age`, or a release binary; `archive.age` takes a
   path). Nothing is installed on the target: it needs `sh`, `cat`, `mv`, `rm`, `find`,
   `du`, `df` and `sha256sum` (or `shasum`), which any Linux or macOS has.
2. **Create the key pair:**

   ```bash
   vidette archive keygen
   # private key: ~/.config/vidette/archive.key (0600; it never leaves this machine)
   # For the config:
   #   archive:
   #     recipient: age1…
   #     identity_file: ~/.config/vidette/archive.key
   ```

   **Back up the private key** somewhere safe and offline (a password manager, a printed
   copy). Without it the archive cannot be read, by anyone, including you.
3. **Let this machine log in to the target with a key** (`ssh-copy-id user@host`), and
   check that `ssh -o BatchMode=yes user@host true` works without a prompt.
4. **Add the section** to the server's config ([configuration.md](configuration.md)):

   ```yaml
   archive:
     enabled: true
     target: user@backup-host:vidette-archive   # or ssh://user@host:2222/path, or a folder
     recipient: age1…                           # the public key from step 2
     identity_file: ~/.config/vidette/archive.key
     keep_days: 7          # the target keeps this many days
     max_size: 200GB       # ...and at most this much (oldest days go first)
     min_free: 20GB        # nothing is sent while the target has less free
     keep_local: 1d        # here: copied clips older than a day go (default: forever)
     window: 01:00-07:00   # when it runs, local time
     bandwidth: 3MB        # per second
   ```
5. **Check, then try one run now:**

   ```bash
   vidette archive --config ~/.config/vidette/vidette.yaml check
   vidette archive --config ~/.config/vidette/vidette.yaml sync --now --dry-run
   vidette archive --config ~/.config/vidette/vidette.yaml sync --now
   ```

From then on `vidette serve` runs it in the window every night, and early, any time of
day, when a clip folder fills up ([below](#before-a-folder-is-full)). `vidette archive` reads
only the `storage`, `clip_folders`, `managed_cameras`, `people` and `archive` sections of
the config: no bot token or model key is needed.

## What a run does

1. **The target first** (not on vacation): day folders older than `keep_days` go, then
   the oldest days while the archive is over `max_size` (never the newest day). `.part`
   files of an interrupted run older than an hour are removed.
2. **Copy**, oldest clip first across all cameras: every clip with video, older than
   `settle` (30 min), not yet copied, and from a day the target still keeps. One clip is
   one object: its video and sidecar (`clips/`), its key frames (`frames/<id>/`) and face
   crops (`faces/<id>/`), as a tar stream encrypted to the recipient. The stream goes
   straight to the target, nothing is written here on the way, at most `bandwidth` bytes
   a second (`vacation_bandwidth` on vacation outside the window).
3. **Verify** each object: it lands as `.<name>.part`, its SHA-256 is computed there and
   compared with the one computed here while it was sent; only then is it renamed into
   place and written to `<dataset>/.vidette/archive.jsonl`. Anything else is a failed
   copy: counted, logged, sent again the next run. Three failures in a row end the run
   (the target is probably unreachable); serve tries again 15 minutes later while the
   window lasts.
4. **Here** (not on vacation, only with `keep_local`): a clip older than `keep_local`
   with a verified copy is deleted, unless something else keeps it, by the rules of
   [`--prune-oldest`](collect.md#pruning-the-oldest-clips---prune-oldest): labels,
   alerts and marks. A clip kept only near an alert goes too, and one kept only for its
   faces gives up its video ([below](#what-a-copy-lets-go-here)). When the collectors'
   caps make room they delete copied clips first.
5. **Stop** when the window ends, when the target would drop under `min_free`, or when
   serve stops. What is left goes the next night; `/status` says how many.

## Before a folder is full

A busy camera fills its folder in a day, and between two nights its collector's pruner
deletes the clips nothing keeps an hour after they are recorded, before any copy. So
`vidette serve` also runs the archive early, at any time of day
([ADR-0039](architecture/adr/0039-archive-before-the-folder-is-full.md)), when a folder
it copies:

- holds `early.high_water` (80 %) of its collector's `--max-size`;
- is on a disk with less than its collector's `--min-free` plus `early.disk_margin` (5 GB)
  free;
- lost a motion clip since the last run started (the collector's `not_kept_at`).

The collector writes its `--max-size`, `--min-free` and `--prune-min-age` to its state file
(`.vidette/collect-state.json`, `limits`); serve measures the folder and the disk itself. A
collector started before this version does not write its cap: restart it once.

An early run comes at most every `early.every` (30 min) after the last run started,
never while another run holds the lock, and ignores the window. It first copies the
clips nothing keeps from the folders that called it, since the pruner takes those next,
then everything else, oldest first. After the copy, and after `keep_local`, it makes room
**with copies only**: clips with a verified copy that nothing keeps go, oldest first, until
each folder that called it is down to `early.low_water` (70 %) of its cap, and each disk that
called it is back at its floor plus twice the margin. Never a clip without a copy, never one
kept for a label, an alert or mark, the moment of an alert or faces within their share, and
never one younger than the collector's `--prune-min-age`. On vacation, and with
`keep_local: forever`, only a low disk is relieved.

A folder full of clips that something keeps stays full: an early run copies them, but it
does not delete them here. On a test deployment the street camera's 30 GB were 25 GB of
clips near an alert.

When a run fails (the target unreachable, three failures in a row), the bot says so once a
day, without a sound, in the alerts topic. `/status` keeps the details, and an early run
shows there as "(early: Street)".

```bash
vidette archive --config ~/.config/vidette/vidette.yaml check          # what calls a run now
vidette archive --config ~/.config/vidette/vidette.yaml sync --early   # one early run by hand
```

The state of the last run is in `archive-state.json` next to serve's database, and in
`/status`:

```text
🗄 Archive: last copy 03:12, 1,523 clips, 31.2 GB
There: 4 day(s), 118 GB, 61.4 GB free
```

## What a copy lets go here

A clip that the pruner keeps only because it was recorded near an alert (the other
cameras at that moment), or only because of its faces, stops being kept here once the
archive holds a verified copy of it and it is older than `keep_local`
([ADR-0040](architecture/adr/0040-a-copy-lets-a-clip-near-an-alert-go.md)):

| Kept because | With a verified copy older than `keep_local` |
|---|---|
| labelled | stays |
| an alert or a mark | stays |
| near an alert | may go, whole |
| faces | its video may go; the face report, key frames and crops stay |

This holds for the collector's pruner, for `keep_local` and for early runs, but not on
vacation and not with `keep_local: forever`. "Verified" means the copy's SHA-256 matched on
the configured target, and its day folder is still there. On a test deployment, clips near
an alert were 27 of the street camera's 34 GB.

## Clips back from the archive, in the bot

When the bot is asked for a clip that is gone here but is in the archive, it reads it back
from the archive and sends it. This covers the 🎞 whole-clip button, the other cameras of
an alert, and a video asked for in plain words.

- While it waits, it says "📦 Getting the clip from the archive…".
- The copy is checked against the SHA-256 recorded when it was sent, decrypted with
  `archive.identity_file`, and unpacked into `<storage.media_dir>/restored/<camera>/`.
- It stays there a day: a second ask within the day sends that copy at once.
- A restored clip never enters a clip folder: it is not judged again, and no collector
  counts it against its cap.
- At most four clips of a camera are read back for one window.
- When the archive's machine is off or offline, the bot says so in one line and sends
  nothing.

## Vacation mode

When you are away, nothing should be deleted until you are back: the week that matters is
the one you missed.

```bash
vidette archive vacation on      # or /vacation in the bot, with a button to turn it off
vidette archive vacation off
```

While it is on:

- nothing is deleted here by `keep_local`, and nothing on the target by `keep_days` or
  `max_size`;
- the archive copies every `vacation_every` (1 h), any time of day, at
  `vacation_bandwidth` (1 MB/s) outside the night window;
- what still holds is safety: the target's `min_free`, and the collectors' disk caps
  (which delete the clips that already have a copy first).

`/status` shows "🏖 On vacation since …" until it is turned off. It is a file next to the
database (`vacation-mode.json`); a file that exists but cannot be read counts as on.

## Restore

```bash
vidette archive list
vidette archive restore street 2026-11-20 --to ~/restored            # a whole day
vidette archive restore street 2026-11-20 --clip 20261120-231200 --to ~/restored
```

Objects are decrypted with `archive.identity_file` (or `--identity`) and extracted with
their dataset layout (`clips/`, `frames/`, `faces/`), so a restored folder can be read by
`vidette label` and `vidette eval` like any dataset. Without Vidette:
`age -d -i archive.key 20261120-231200.tar.age | tar -x`.

## Imports

A folder that is not a camera's daily clips (an old dataset, a camera that was replaced)
goes to `kept/<name>/`, which `keep_days` and `max_size` never touch:

```bash
vidette archive put ~/vidette-data/old-camera --name old-camera-2026-11 --delete
```

It is sent in parts of about `--part-size` (1 GB); every part is read back, decrypted and
each file's SHA-256 compared with the original, and only then, with `--delete`, is the
folder deleted here. Delete an import on the target by hand when it is no longer needed.

## Budgets

| | |
|---|---|
| Compute | `age` encrypts at hundreds of MB/s on one core: a night of clips costs seconds of CPU. Tar and hashing are a read of each clip |
| Storage | here: nothing extra (no encrypted copy on disk). There: about a day of clips per day kept, plus a few kB per clip |
| Network | every clip once, at `bandwidth`: at night, and during the day for folders over their high water (about 2 GB an hour on a test deployment, a fifth of each hour at 3 MB/s, shared with the cloud judge) |
| Latency | none for alerts: the archive runs in its own thread; day runs share the uplink. A clip asked for that is only in the archive takes a read over the network (seconds to a minute for 20 to 60 MB) |

## Security

- The private key never leaves this machine, and the target only stores and checksums
  ciphertext. The SSH login is the user's own (`BatchMode`: no password prompts); its
  connection is reused for the run (`ControlMaster`, a socket in `~/.cache/vidette/ssh`,
  0700).
- File names on the target say the camera, the day and the clip's time; the content does
  not leak.
- `encrypt: false` sends plain tar files: only for a disk that is as private as this one.
