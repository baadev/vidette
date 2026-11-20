# ADR-0024: Cameras added from the web app; the server supervises their recorders

- **Status:** proposed (on the `product-polish` line)
- **Date:** 2026-11-20

## Context

A camera without Frigate reaches Vidette through `vidette collect` (ADR-0010, ADR-0011):
one process per camera that records motion clips into a folder, which `clip_folders:`
then reads. Running it meant, per camera: a file with the RTSP URL, a launchd or systemd
unit written by hand, an entry in the config and a restart. Nothing showed whether a
recorder was alive. That is acceptable for the person who wrote it and for nobody else.

ADR-0009 put camera adapters out of scope, and that stands: Vidette is not an NVR, has no
live view and no timeline. But "add a camera" is the first thing a person does, and a
product cannot hand them a terminal for it.

## Decision

- **The web app adds cameras.** The list lives in the `managed_cameras` table (it existed
  since v0.1, unused on v0.2). A camera's RTSP URL, with its credentials, is kept in one
  private file and never in the database or an API answer.
- **The server supervises one `vidette collect` child process per camera**: start with the
  server, restart with backoff, clean stop, a log per camera. No new recording code: the
  child is the same CLI with the same limits, so everything measured about `collect` holds.
- **A managed camera's folder joins `config.clip_folders` at runtime**, in the same list
  object every subsystem already reads, so judges, Telegram, the assistant and incidents
  see it without knowing where it came from.
- **Discovery is local, explicit and narrow**: a button, the private /24, four ports, one
  ONVIF multicast question, a never-touch list that wins over everything.
- **Health is facts and codes**; sentences belong to the client.

## Consequences

- Budgets: one `collect` per camera, as before (measured in docs/collect.md); the server
  itself adds a TCP connect per camera every 30 s at most and a folder walk a minute, both
  only while the Cameras page is open or the API is polled. No new dependency.
- The server's process tree now includes ffmpeg children. They are in the server's process
  group, so a service manager's stop takes them down; a SIGKILL of the server alone leaves
  an orphan, which the next start stops by the folder's lock.
- The Docker image has had no ffmpeg since v0.2. Shipping the recorder there means adding
  it back (about 80 MB); that is a separate decision.
- Cameras under Frigate are untouched: they stay Frigate's.

## Alternatives considered

- **Generate service files from the app.** Still two supervisors to debug and nothing
  portable between launchd, systemd and Docker.
- **Run collectors as asyncio tasks inside the server.** One crash domain for recording and
  judging; a child process keeps them apart and is what is already tested.
- **A restreamer (go2rtc) as the camera layer.** Tried on a test deployment and removed:
  one more program to run, and its splices had to be repaired in the collector.
