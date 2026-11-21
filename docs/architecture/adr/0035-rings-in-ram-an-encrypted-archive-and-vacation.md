# ADR-0035: The rings live in RAM, the clips go to an encrypted archive, and vacation keeps everything

- **Status:** accepted, amends 0011 and 0031
- **Date:** 2026-11-21

## Context

A continuous camera passes its whole stream through the collector's ring (ADR-0011): the
ring is a lookback buffer that exists so a clip can start a few seconds before the motion
that triggered it. Every byte the camera sends is written once and deleted within the
hour. On a test deployment (a laptop with a 512 GB SSD and 16 GB of RAM, two 4K cameras
and one 1080p camera) the rings and the clips cut out of them wrote about 9.5 GB an hour,
about 230 GB a day, roughly 80 TB a year: the SSD's wear for a buffer nobody watches.
Each clip was also cut from the ring into `.partial/` and then remuxed into `clips/`,
so every kept clip was written twice.

The same deployment keeps about 34 GB of clips a day (12 GB street, 20 GB door, 2 GB
yard) on a disk with about 12 GB free. Its owner wants about a week of history, not a
day, and would rather not buy storage for it; a second machine with free disk exists,
but it is not his to read footage on. And when he travels, nothing should be deleted
until he is back: the week that matters is the one he was away.

## Decision

1. **The ring may live on a disk of its own: `vidette collect --ring-dir DIR`.** The ring
   goes to `DIR/<camera>/ring/` and clips are cut next to it, in `DIR/<camera>/.partial/`,
   so the SSD sees only the finished MP4, its key frames and its sidecar. `DIR` is meant to
   be a RAM disk (`deploy/macos/vidette-ramdisk.sh`, created at login by
   `dev.vidette.ramdisk`; a tmpfs on Linux). On that disk the ring is held to
   `--ring-size` and never into the disk's last `--ring-min-free` (64 MB): several
   cameras share it, so `--ring-min-age` (which lets a ring on the dataset's disk grow past
   its size for half an hour) does not apply there. A cut that would not fit goes to the
   dataset's `.partial/` as before. `managed_cameras.ring_dir` does the same for cameras
   added from the web app.
2. **A missing ring dir is waited for, then replaced, then taken back.** At start the
   collector waits `--ring-wait` (30 s) for the directory (the RAM disk is created at login,
   in parallel with the collectors), then keeps the ring in the dataset with a warning,
   looks for the directory every minute and moves the ring there when it appears (one
   reconnect, a few seconds). A ring dir on the same disk as the dataset, or one that is
   full, is reported. Nothing on the RAM disk survives a restart, and nothing there needs
   to: a clip that was being cut is adopted from there when the collector restarts
   without a reboot.
3. **The clips go to an archive, encrypted here: `vidette archive` and `archive:` in the
   server config.** Each clip with its sidecar, key frames and face crops is one object:
   a tar stream encrypted with [age](https://age-encryption.org) to a public key, sent
   through SSH (or written to a folder: a NAS mount, a USB disk) as
   `<camera>/<YYYY-MM-DD>/<clip>.tar.age`. Nothing is written locally on the way. The
   private key stays on this machine (0600); the target only ever holds ciphertext.
   Encryption is on by default, and an archive without a recipient key is a config error.
4. **A copy counts only once it is verified.** The object lands as `.<name>.part`, its
   SHA-256 is computed there and compared with the one computed here while it was sent,
   and only then is it renamed into place and written to the dataset's
   `.vidette/archive.jsonl`. Imports (`vidette archive put … --delete`) are read back,
   decrypted, and each file's SHA-256 compared with the original before anything is
   deleted.
5. **At night, at a capped rate, oldest first.** `vidette serve` runs the archive once in
   `archive.window` (01:00-07:00) at `archive.bandwidth` (3 MB/s), oldest clips first
   across cameras, and stops at the window's end; what is left goes the next night. The
   target keeps `keep_days` (7) of day folders and at most `max_size`; nothing is sent
   while it has less than `min_free`. On the target only `sh`, `cat`, `mv`, `rm`, `find`,
   `du`, `df` and `sha256sum` are used: nothing to install there.
6. **Local retention follows the archive, opt-in.** With `keep_local: 1d`, a clip older
   than a day is deleted here once its copy is verified and nothing else keeps it (the
   rules of `--prune-oldest`: labels, alerts and marks, the moment of an alert, faces).
   The default is `forever`: the collectors' caps alone decide, as before. The pruner
   prefers clips with a verified copy when it must make room: deleting them loses nothing.
7. **Vacation keeps everything.** `vidette archive vacation on`, or the bot's /vacation,
   writes `vacation-mode.json` next to the database (the incident-mode pattern,
   ADR-0022). While it is there nothing is deleted on either side (no `keep_local`, no
   `keep_days`, no `max_size`; only the target's `min_free` and the collectors' disk caps
   still hold, the latter deleting archived clips first), and the archive runs every
   `vacation_every` (1 h) at `vacation_bandwidth` outside the night window. /status shows
   it, and the archive's last run, until it is turned off. A vacation file that cannot be
   read counts as vacation.

## Consequences

- Measured on the test deployment (block-device write counters, 16 minutes after the
  switch): the RAM disk took about 9.5 GB an hour of writes off the SSD (the rings and the
  cuts). What the collectors and the server still wrote to the SSD (clips, early windows,
  key frames, sidecars, the database) was about 3.2 GB an hour, measured from the files
  written: about a quarter of the 12.7 GB an hour before. The SSD as a whole still wrote
  about 33 GB an hour, nearly all of it other software on that laptop: the tenfold drop
  hoped for the whole SSD only holds on a machine that does nothing else.
- The RAM disk costs its size in memory once it has filled (macOS gives a RAM disk's
  pages back only when it is ejected): 1.4 GB on the test deployment for rings of 300,
  250 and 100 MB, about 5, 5 and 45 minutes of video, plus room for three clips being cut.
  A ring that short cannot give a clip more than a few minutes of history: incident mode
  (ADR-0022) keeps a continuous camera's uncut stretches back to the alert's moment only
  if the alert comes within the ring's length, where a 30-minute ring on the SSD always
  could.
- An archive is only as good as its key. Losing the private key loses the archive; the
  key file must be backed up somewhere offline, and `vidette archive check` says whether
  the configured key matches the recipient.
- A night's copy of 34 GB at 3 MB/s takes about three hours and shares the uplink with the
  judge: the cap is the guard, and it is the user's to set. A target with less room than
  `keep_days` needs is held by `max_size`; the archive then keeps fewer days, oldest out
  first, and says so in `vidette archive check`.
- The copy is a snapshot: a sidecar changed after its night (a face decision, a label)
  is not sent again.
- Tripwire: if a RAM disk turns out to be paged to disk under memory pressure on some
  system, or the archive's nightly copy cannot finish inside its window on typical
  uplinks, revisit: smaller rings, or re-encoded archive copies.

## Alternatives considered

- **A RAM ring inside ffmpeg (a pipe, a memory buffer):** the cutter reads finished
  segments by name, and the early-window and incident paths read the open one; a file
  system on a RAM disk keeps all of that unchanged.
- **Encrypting each clip to a file, then rsync:** writes every clip a second time on the
  disk the change exists to spare, and needs rsync on both sides (the test target had none).
- **Encrypting on the target, or an encrypted file system there:** the target could read
  the footage while it is being written; the point is that it never can.
- **A cloud bucket:** a destination the user did not choose to send footage to
  (principle 4); a bucket mounted as a folder works with the folder target.
- **Vacation as "incident mode for a week":** incident mode keeps everything a camera
  sees, 7 GB an hour on the test deployment; vacation is about not deleting what is kept.
