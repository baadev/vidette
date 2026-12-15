"""The other cameras at the moment of an event (ADR-0017, docs/other-cameras.md).

An event is one clip of one camera. A person walking along a street is usually on two or
three cameras within a minute, and a battery camera records only while it is awake, so
each camera has its own clips with gaps between them. For an event this module finds
every clip of every clip-folder camera that overlaps a window around the event's moment
(by default 15 s before to 45 s after the moment a person was first seen), the event's
own camera included, and says what is known about each:

- the clip's own event, when Vidette made one of it: the verdict's scenario and how many
  people the judge counted;
- **the same person**, only by face: an anonymous identity or an enrolled person found in
  both this event and that clip (ADR-0014, ADR-0016). Without a face nothing says "the
  same person"; a clip at the same moment is only that. Nothing about how anyone looks
  (clothes, height, colour) is ever used to link people;
- whether its place in time is **approximate**: clip times are the collector's stamps on
  each camera's clock (ADR-0015), within a few seconds of the cameras' on-screen clocks for
  cameras that stream all the time, but a camera whose video reaches the collector late
  (`cross_camera.lag_up_to`) may show a moment up to that long before its stamp. Such a
  camera's clips are searched that much later and marked approximate.

The whole stay (ADR-0046): asked for "the whole video" of an alert, the window is not the
fixed one around the moment but every event of the alert's camera with a person in it
that follows the previous one within `STAY_GAP_S` (a person standing still stops the
motion detector; the next movement starts a new event), from the first to the last, plus
the clips of other cameras with the same face. Nothing here says the events show one
person: they show a person, without a break longer than `STAY_GAP_S`.

Found on demand from the clip folders, never stored: a clip that arrives after the event
is found too. Read-only: the folders are not touched. A clip no longer here but in the
archive is read back when the caller passes `archive` (ADR-0040): the bot does, and says
so while it waits.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from vidette.clipfolder import SOURCE, clip_incident, find_clips, stamp_from_name
from vidette.collect.clips import load_meta
from vidette.core.config import ClipFolderConfig, VidetteConfig
from vidette.db import EventRow
from vidette.ffmpeg import MediaToolError, binary, probe, run
from vidette.stitch import Piece, Stitched, Tile, stitch, stitch_whole
from vidette.telegram.excerpt import cut
from vidette.telegram.i18n import t

STAMP_SLACK_S = 600.0  # a clip's name is its start; clips can be long (a wake period)
_STAMP = re.compile(r"(\d{8})-(\d{6})")


@dataclass(frozen=True)
class Window:
    moment: float  # when a person was first seen, else the event's start
    start: float
    end: float


@dataclass
class LinkedClip:
    camera: str
    path: Path
    started_at: float
    ended_at: float
    own: bool = False  # the event's own clip
    approximate: bool = False  # this camera's clips can arrive late: its time is a guess
    event_id: str | None = None  # the clip's own event, when there is one
    scenario: str | None = None  # that event's verdict
    persons: int | None = None
    identities: set[int] = field(default_factory=set)  # faces in it (identity numbers)
    people: set[str] = field(default_factory=set)  # enrolled people recognized in it
    same_person: bool = False  # a face also seen in the event (identity or enrolled)
    restored: bool = False  # read back from the archive (ADR-0040): no longer here

    def overlap(self, window: Window) -> float:
        return max(0.0, min(self.ended_at, window.end) - max(self.started_at, window.start))


@dataclass
class Linked:
    event_id: str
    camera: str
    window: Window
    clips: list[LinkedClip]  # the event's own first, then by start time
    archive_error: str | None = None  # clips in the archive that could not be read back

    @property
    def others(self) -> list[LinkedClip]:
        return [clip for clip in self.clips if not clip.own]

    def cameras(self) -> list[str]:
        seen: list[str] = []
        for clip in self.clips:
            if clip.camera not in seen:
                seen.append(clip.camera)
        return seen

    def silent_cameras(self, configured: Iterable[str]) -> list[str]:
        """Configured cameras with no clip in the window: asleep, or nothing moved."""
        have = set(self.cameras())
        return [camera for camera in configured if camera not in have]


def moment_of(row: EventRow) -> float:
    """When the event's subject was first seen (the judge's first frame with a person),
    else when its clip started."""
    timeline = (row.intent or {}).get("timeline")
    if isinstance(timeline, Mapping):
        seen = timeline.get("person_seen")
        if isinstance(seen, int | float) and row.started_at <= seen <= row.started_at + 3600:
            return float(seen)
    return row.started_at


MAX_ASKED_S = 300.0  # "N seconds before/after" asked in the chat: at most this many


def window_around(
    moment: float,
    config: VidetteConfig,
    *,
    before: float | None = None,
    after: float | None = None,
) -> Window:
    """`cross_camera.before` to `.after` around the moment, or the seconds asked for
    (0 to MAX_ASKED_S each)."""
    cross = config.cross_camera
    back = cross.seconds("before") if before is None else min(max(before, 0.0), MAX_ASKED_S)
    ahead = cross.seconds("after") if after is None else min(max(after, 0.0), MAX_ASKED_S)
    return Window(moment, moment - back, moment + ahead)


def _named_start(path: Path) -> float | None:
    match = _STAMP.search(path.stem)
    return None if match is None else stamp_from_name(match.group(0))


def clips_between(
    folder: ClipFolderConfig, start: float, end: float, *, lag_s: float = 0.0
) -> list[tuple[Path, float, float]]:
    """Clips of `folder` that may show a moment in [start, end]: (path, start, end) by
    their stamps. With `lag_s`, a clip stamped up to that much after `end` still counts
    (its video arrived late, so it shows earlier moments than its stamp)."""
    found: list[tuple[Path, float, float]] = []
    for clip in find_clips(folder.path):
        named = _named_start(clip)
        if named is not None and not (start - STAMP_SLACK_S <= named <= end + lag_s + 60):
            continue
        try:
            incident = clip_incident(folder, clip)
        except (OSError, ValueError):
            continue
        began, ended = incident.started_at, incident.ended_at or incident.started_at
        if began - lag_s <= end and ended >= start:
            found.append((clip, began, ended))
    return sorted(found, key=lambda item: item[1])


def is_portrait(clip: Path) -> bool:
    """Taller than wide as shown: from a `vidette collect` sidecar (size and rotation);
    False when unknown."""
    meta = load_meta(clip.with_suffix(".json"))
    if meta is None or not meta.width or not meta.height:
        return False
    tall = meta.height > meta.width
    return not tall if meta.rotation in (90, 270) else tall


def tiles_for(linked: Linked) -> list[Tile]:
    """The mosaic's tiles: one per camera, the event's own camera first."""
    tiles: dict[str, Tile] = {}
    for clip in linked.clips:
        tile = tiles.get(clip.camera)
        if tile is None:
            tile = tiles[clip.camera] = Tile(clip.camera, portrait=is_portrait(clip.path))
        tile.pieces.append(Piece(clip.path, clip.started_at, clip.ended_at))
    return list(tiles.values())


async def _sounded(piece: Piece) -> Piece:
    try:
        info = await probe(piece.path)
    except MediaToolError:
        return piece
    return Piece(piece.path, piece.started_at, piece.ended_at, audio=info.audio is not None)


async def with_sound(tiles: list[Tile]) -> list[Tile]:
    """The same tiles, each piece marked with whether its clip has sound (ADR-0046):
    clips recorded before sound was on have none."""
    for tile in tiles:
        tile.pieces = list(await asyncio.gather(*(_sounded(p) for p in tile.pieces)))
    return tiles


def sound_camera(tiles: list[Tile], first: str) -> str | None:
    """Whose sound a video carries: camera `first` (the event's) when it recorded any,
    else the first tile that did, else none."""
    voiced = [t.camera for t in tiles if any(p.audio for p in t.pieces)]
    if first in voiced:
        return first
    return voiced[0] if voiced else None


def _faces(intent: Mapping[str, Any] | None) -> tuple[set[int], set[str]]:
    """Identity numbers and enrolled people's ids in an event's face report."""
    people = (intent or {}).get("people")
    seen = people.get("seen") if isinstance(people, Mapping) else None
    identities: set[int] = set()
    known: set[str] = set()
    for face in seen if isinstance(seen, list) else []:
        if not isinstance(face, Mapping):
            continue
        brief = face.get("identity")
        if isinstance(brief, Mapping) and isinstance(brief.get("id"), int):
            identities.add(int(brief["id"]))
        if face.get("status") == "known" and isinstance(face.get("person"), str):
            known.add(str(face["person"]))
    return identities, known


def _verdict(intent: Mapping[str, Any] | None) -> tuple[str | None, int | None]:
    verdicts = (intent or {}).get("verdicts")
    if not isinstance(verdicts, list) or not verdicts or not isinstance(verdicts[0], Mapping):
        return None, None
    first = verdicts[0]
    label = first.get("label") if isinstance(first.get("label"), str) else None
    persons = first.get("persons") if isinstance(first.get("persons"), int) else None
    return label, persons


class EventSource(Protocol):
    """The slice of `Database` this module reads."""

    async def get_event_by_source(self, source: str, source_ref: str) -> EventRow | None: ...


async def find_linked(
    row: EventRow,
    config: VidetteConfig,
    db: EventSource,
    *,
    at: float | None = None,
    cameras: Iterable[str] | None = None,
    before: float | None = None,
    after: float | None = None,
    archive: ArchiveSource | None = None,
    window: Window | None = None,
) -> Linked:
    """Every clip-folder clip around the event's moment (or `at`), the event's own clip
    first. `cameras` limits the search to those cameras; `before`/`after` (seconds)
    replace the configured window, `window` replaces it outright (the whole stay). `db`
    answers `get_event_by_source` (the event database). With `archive`, clips gone from
    a folder but in the archive are read back and count as that folder's."""
    moment = at if at is not None else moment_of(row)
    if window is None:
        window = window_around(moment, config, before=before, after=after)
    wanted = None if cameras is None else set(cameras)
    folders = [f for f in config.clip_folders if wanted is None or f.camera in wanted]
    own_path = Path(row.clip_path).resolve() if row.clip_path else None
    my_ids, my_people = _faces(row.intent)
    clips: list[LinkedClip] = []
    archive_error: str | None = None
    for folder in folders:
        lag = config.cross_camera.lag_s(folder.camera)
        found = await asyncio.to_thread(clips_between, folder, window.start, window.end, lag_s=lag)
        here = [(path, began, ended, False) for path, began, ended in found]
        if archive is not None:
            back = await archive(folder, window.start, window.end, lag)
            archive_error = archive_error or back.error
            here += await asyncio.to_thread(_restored_between, folder, back.paths, window, lag)
            here.sort(key=lambda item: item[1])
        for path, began, ended, restored in here:
            original = folder.path / "clips" / path.name if restored else path
            own = own_path is not None and original.resolve() == own_path
            linked = LinkedClip(
                camera=folder.camera, path=path, started_at=began, ended_at=ended, own=own,
                approximate=lag > 0, restored=restored,
            )  # fmt: skip
            source_ref = (folder.path / original.relative_to(folder.path)).as_posix()
            event = await db.get_event_by_source(SOURCE, source_ref)
            if event is not None:
                linked.event_id = event.id
                linked.scenario, linked.persons = _verdict(event.intent)
                linked.identities, linked.people = _faces(event.intent)
            if not own:
                linked.same_person = bool(
                    (my_ids & linked.identities) or (my_people & linked.people)
                )
            clips.append(linked)
    own_wanted = wanted is None or row.camera in wanted  # "only the yard" means only the yard
    if own_path is not None and own_wanted and not any(c.own for c in clips) and own_path.is_file():
        clips.append(
            LinkedClip(row.camera, own_path, row.started_at, row.ended_at or row.started_at,
                       own=True, approximate=config.cross_camera.lag_s(row.camera) > 0)
        )  # fmt: skip
    clips.sort(key=lambda c: (not c.own, c.started_at))
    return Linked(row.id, row.camera, window, clips, archive_error=archive_error)


def _restored_between(
    folder: ClipFolderConfig, paths: list[Path], window: Window, lag: float
) -> list[tuple[Path, float, float, bool]]:
    """Restored clips (in the restore folder, the dataset's layout) that overlap the
    window, read by their sidecars as if they were still in `folder`."""
    found: list[tuple[Path, float, float, bool]] = []
    for path in paths:
        there = folder.model_copy(update={"path": path.parent.parent})
        try:
            incident = clip_incident(there, path)
        except (OSError, ValueError):
            continue
        began, ended = incident.started_at, incident.ended_at or incident.started_at
        if began - lag <= window.end and ended >= window.start:
            found.append((path, began, ended, True))
    return found


async def find_around(
    moment: float,
    config: VidetteConfig,
    db: EventSource,
    *,
    cameras: Iterable[str] | None = None,
    before: float | None = None,
    after: float | None = None,
    archive: ArchiveSource | None = None,
) -> Linked:
    """Every clip-folder clip around a moment, with no event to start from (a question
    like "what did the cameras record at 12:01?"). Nothing is "the same person" here."""
    nobody = EventRow(
        id="", camera="", started_at=moment, ended_at=moment, state="observed", kinds=[],
        zones=[], geometry={}, summary=None, intent=None, policy=None, feedback=None,
        snapshot_path=None, clip_path=None,
    )  # fmt: skip
    return await find_linked(
        nobody, config, db, at=moment, cameras=cameras, before=before, after=after,
        archive=archive,
    )  # fmt: skip


def clock_text(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


# A time no clip covers is not a time nobody was there: a camera records on motion, and a
# person standing still makes none (15.12: a man stood by the fence for a minute and a
# half between two clips; asked for that minute, the bot said the camera registered
# nothing). The answer names the camera's nearest clips on either side instead.
NEAREST_SEARCH_S = 7200.0  # the nearest clip before or after a gap is looked for this far


@dataclass(frozen=True)
class Nearest:
    """One camera's clips on either side of a stretch it has no clip for."""

    camera: str
    before: tuple[float, float] | None  # (start, end) of the last clip that ended before
    after: tuple[float, float] | None  # of the first clip that started after


def nearest_clips(
    folder: ClipFolderConfig,
    start: float,
    end: float,
    *,
    search_s: float = NEAREST_SEARCH_S,
) -> Nearest:
    """The last clip of `folder` that ended by `start` and the first that began at or
    after `end`, each within `search_s` (by the clips' sidecars)."""
    earlier = [c for c in clips_between(folder, start - search_s, start) if c[2] <= start]
    later = [c for c in clips_between(folder, end, end + search_s) if c[1] >= end]
    before = max(earlier, key=lambda c: c[2], default=None)
    after = min(later, key=lambda c: c[1], default=None)
    return Nearest(
        folder.camera,
        None if before is None else (before[1], before[2]),
        None if after is None else (after[1], after[2]),
    )


@dataclass
class FromArchive:
    """Clips of one camera read back from the archive for a window (ADR-0040): their
    videos in the restore folder, with their sidecars beside them."""

    paths: list[Path] = field(default_factory=list)
    error: str | None = None  # why the others could not be read back


# (folder, start, end, lag_s) → the folder's clips in the archive for that window
ArchiveSource = Callable[[ClipFolderConfig, float, float, float], Awaitable[FromArchive]]


def describe(
    linked: Linked, *, camera_name: Callable[[str], str], configured: Iterable[str]
) -> list[str]:
    """Plain lines, in the bot's language, about what each camera recorded at that moment.
    A late camera's clip that only might show the moment is left out when the same camera
    has one that overlaps the window by its stamps."""
    lines: list[str] = []
    inside = {c.camera for c in linked.clips if c.overlap(linked.window) > 0}
    for clip in linked.clips:
        if clip.overlap(linked.window) <= 0 and clip.camera in inside:
            continue
        name = camera_name(clip.camera)
        span = f"{clock_text(clip.started_at)}–{clock_text(clip.ended_at)}"
        if clip.approximate:
            span = t("linked.around", span=span)
        parts = [f"{name}: {span}"]
        if clip.own:
            parts.append(t("linked.this_event"))
        elif clip.same_person:
            parts.append(t("linked.same_person"))
        elif clip.persons:
            parts.append(t("linked.person_no_face"))
        if clip.restored:
            parts.append(t("linked.from_archive"))
        lines.append(", ".join(parts))
    silent = linked.silent_cameras(configured)
    if silent:
        names = ", ".join(camera_name(c) for c in silent)
        lines.append(t("linked.nothing", names=names))
    if linked.archive_error:
        lines.append(t("linked.archive_failed", what=linked.archive_error))
    return lines


MOSAIC_DIR = "linked"  # under storage.media_dir
MOSAIC_KEEP_S = 86400.0  # stitched videos are removed a day after they were made


def _prune(folder: Path, now: float) -> None:
    for old in folder.glob("*.mp4"):
        with contextlib.suppress(OSError):
            if now - old.stat().st_mtime > MOSAIC_KEEP_S:
                old.unlink()


async def mosaic(
    linked: Linked, config: VidetteConfig, *, now: float | None = None
) -> Stitched | None:
    """The cameras at the event's moment as one video (or its parts), made on request
    under `media_dir/linked/` (2 to 3 s for a minute of three cameras on an Apple-silicon
    Mac) and removed a day later. None when only the event's own camera recorded anything
    in the window. Raises MediaToolError when ffmpeg is missing or fails."""
    import time

    tiles = tiles_for(linked)
    if len([t for t in tiles if t.pieces]) < 2:
        return None
    folder = config.storage.media_dir / MOSAIC_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = "|".join(f"{c.path}:{c.started_at:.2f}:{c.ended_at:.2f}" for c in linked.clips)
    key = hashlib.sha256(f"{stamp}|{linked.window}".encode()).hexdigest()[:12]
    out = folder / f"{linked.event_id}-{key}.mp4"
    await asyncio.to_thread(_prune, folder, now if now is not None else time.time())
    tiles = await with_sound(tiles)
    return await stitch(
        tiles, linked.window.start, linked.window.end, out,
        max_mb=config.cross_camera.max_video_mb, sound=sound_camera(tiles, linked.camera),
    )  # fmt: skip


# --- each camera's own video, at its own resolution -----------------------------------------
# What the bot sends when asked for a video "in high quality" or from named cameras: not
# the mosaic (640-pixel tiles, 15 frames a second) but what each camera recorded, cut to
# the window with a stream copy (vidette.telegram.excerpt.cut). A cut over Telegram's
# limit for a bot's video is encoded again (H.264 at most FIT_LONG_SIDE wide, at the
# bitrate that fits); a 4K H.265 minute is about 70 MB as recorded.
ORIGINALS_MAX_S = 180.0  # never more than this of one camera in one answer
ORIGINALS_MAX_FILES = 6  # videos in one answer, at most
UPLOAD_MAX_MB = 49.0  # Telegram takes a bot's video up to 50 MB
FIT_LONG_SIDE = 2560  # a cut too big for Telegram is encoded again at most this wide
FIT_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class Original:
    camera: str
    path: Path
    started_at: float  # epoch seconds of its first frame (a key frame, maybe before the window)
    ended_at: float
    width: int | None
    height: int | None
    fitted: bool  # encoded again to fit Telegram, else the camera's own stream


async def fit(video: Path, max_mb: float, duration: float) -> None:
    """Encode `video` again, in place, to fit `max_mb`: H.264 at the bitrate that fits
    (a 10 % margin, sound at 96 kbit/s), the long side at most FIT_LONG_SIDE. A second,
    smaller try when the first still does not fit; MediaToolError when that fails too."""
    tmp = video.with_name(video.stem + ".fit.mp4")
    seconds = max(duration, 1.0)
    for share in (0.9, 0.7):
        rate = max(int(max_mb * 8_000_000 * share / seconds) - 96_000, 300_000)
        scale = (
            f"scale='if(gte(iw,ih),min({FIT_LONG_SIDE},iw),-2)'"
            f":'if(gte(iw,ih),-2,min({FIT_LONG_SIDE},ih))'"
        )
        code, _out, err = await run(
            [
                binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(video), "-map", "0:v:0", "-map", "0:a?", "-vf", scale,
                "-c:v", "libx264", "-preset", "veryfast", "-b:v", str(rate),
                "-maxrate", str(int(rate * 1.3)), "-bufsize", str(rate * 2),
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                "-movflags", "+faststart", str(tmp),
            ],
            timeout=FIT_TIMEOUT_S,
        )  # fmt: skip
        if code != 0 or not tmp.is_file():
            tmp.unlink(missing_ok=True)
            raise MediaToolError(f"ffmpeg could not make the video smaller: {err.strip()[-200:]}")
        if tmp.stat().st_size / 1_000_000 <= max_mb:
            tmp.replace(video)
            return
    tmp.unlink(missing_ok=True)
    raise MediaToolError(f"{video.name} does not fit {max_mb:.0f} MB even encoded again")


async def originals(
    linked: Linked, config: VidetteConfig, *, now: float | None = None
) -> list[Original]:
    """Each camera's own recording over the window (at most ORIGINALS_MAX_S), one video
    per clip, the event's camera first, at most ORIGINALS_MAX_FILES; made under
    `media_dir/linked/` and removed a day later like the mosaics. Raises MediaToolError
    when ffmpeg is missing or fails."""
    import time

    folder = config.storage.media_dir / MOSAIC_DIR
    folder.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(_prune, folder, now if now is not None else time.time())
    last = min(linked.window.end, linked.window.start + ORIGINALS_MAX_S)
    made: list[Original] = []
    for tile in tiles_for(linked):
        for piece in tile.pieces:
            start, end = max(linked.window.start, piece.started_at), min(last, piece.ended_at)
            if end - start < 0.5:
                continue
            key = hashlib.sha256(f"{piece.path}:{start:.2f}:{end:.2f}".encode()).hexdigest()[:12]
            out = folder / f"{linked.event_id or 'at'}-{tile.camera}-{key}.mp4"
            began = await cut(piece.path, out, start - piece.started_at, end - piece.started_at)
            first = piece.started_at + began
            fitted = out.stat().st_size / 1_000_000 > UPLOAD_MAX_MB
            if fitted:
                await fit(out, UPLOAD_MAX_MB, end - first)
            info = await probe(out)
            made.append(Original(tile.camera, out, first, end, info.width, info.height, fitted))
            if len(made) >= ORIGINALS_MAX_FILES:
                return made
    return made


# --- the whole stay of a person (ADR-0046) ---------------------------------------------------
# Asked for "the whole video, from start to end" (the bot once sent six pieces of one camera,
# 09:12:26–09:15:26, for a person who stood at a window until 09:18). The window is the chain
# of the alert camera's person events, each starting within STAY_GAP_S of the previous
# one's end, padded, at most STAY_MAX_S; one continuous video (`stitch_whole`).
STAY_GAP_S = 60.0  # a person event this soon after the last one continues the stay
STAY_BEFORE_S = 5.0  # the video starts this long before the first person event
STAY_AFTER_S = 30.0  # and ends this long after the last (someone standing still)
STAY_MAX_S = 1200.0  # never a longer stay than this in one answer
STAY_SEARCH_S = 3600.0  # person events are looked for this far on either side
STAY_EVENTS = 5000  # at most this many events of one camera in that search


def has_person(row: EventRow) -> bool:
    """The judge counted a person in the event, or saw one in a frame."""
    _label, persons = _verdict(row.intent)
    if persons:
        return True
    timeline = (row.intent or {}).get("timeline")
    return isinstance(timeline, Mapping) and isinstance(timeline.get("person_seen"), int | float)


@dataclass(frozen=True)
class Stay:
    start: float  # the first person event's start
    end: float  # the last one's end
    events: tuple[str, ...]  # their ids, in time order
    cut: bool = False  # longer than the limit: only that much of it, around the event


def stay_of(
    row: EventRow,
    rows: Iterable[EventRow],
    *,
    gap_s: float = STAY_GAP_S,
    max_s: float = STAY_MAX_S,
) -> Stay:
    """The stretch of `row`'s camera with a person in view that holds `row`: its person
    events chained while each starts within `gap_s` of the latest end so far. `row`
    belongs to it whether or not it has a person (pure)."""
    spans = {
        (r.started_at, r.ended_at or r.started_at, r.id)
        for r in rows
        if r.camera == row.camera and r.id != row.id and has_person(r)
    }
    spans.add((row.started_at, row.ended_at or row.started_at, row.id))
    chains: list[tuple[float, float, list[str]]] = []
    for began, ended, event_id in sorted(spans):
        if chains and began <= chains[-1][1] + gap_s:
            first, last, ids = chains[-1]
            chains[-1] = (first, max(last, ended), [*ids, event_id])
        else:
            chains.append((began, ended, [event_id]))
    start, end, ids = next(c for c in chains if row.id in c[2])
    cut = end - start > max_s
    if cut:
        start = max(start, min(row.started_at, end - max_s))
        end = start + max_s
    return Stay(start, end, tuple(ids), cut)


class StaySource(EventSource, Protocol):
    """The slice of `Database` the whole stay reads."""

    async def list_events(
        self,
        *,
        camera: str | None = None,
        since_ts: float | None = None,
        until_ts: float | None = None,
        favorite_only: bool = False,
        limit: int = 100,
    ) -> list[EventRow]: ...


async def find_stay(
    row: EventRow,
    config: VidetteConfig,
    db: StaySource,
    *,
    archive: ArchiveSource | None = None,
) -> tuple[Linked, Stay]:
    """The clips of the whole stay around `row`: its camera's over the stay (padded),
    and other cameras' clips only where the same face was seen (ADR-0014, ADR-0016)."""
    rows = await db.list_events(
        camera=row.camera, since_ts=row.started_at - STAY_SEARCH_S,
        until_ts=(row.ended_at or row.started_at) + STAY_SEARCH_S, limit=STAY_EVENTS,
    )  # fmt: skip
    stay = stay_of(row, rows)
    window = Window(moment_of(row), stay.start - STAY_BEFORE_S, stay.end + STAY_AFTER_S)
    linked = await find_linked(row, config, db, window=window, archive=archive)
    linked.clips = [c for c in linked.clips if c.camera == row.camera or c.same_person]
    return linked, stay


async def whole(
    linked: Linked, config: VidetteConfig, *, now: float | None = None
) -> Stitched:
    """The whole stay as one continuous video (or its consecutive parts, each under
    Telegram's limit), with the sound of the event's camera; made under
    `media_dir/linked/` and removed a day later. Raises MediaToolError when ffmpeg is
    missing or fails, ValueError when no camera recorded anything."""
    import time

    folder = config.storage.media_dir / MOSAIC_DIR
    folder.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(_prune, folder, now if now is not None else time.time())
    stamp = "|".join(f"{c.path}:{c.started_at:.2f}:{c.ended_at:.2f}" for c in linked.clips)
    key = hashlib.sha256(f"whole|{stamp}|{linked.window}".encode()).hexdigest()[:12]
    out = folder / f"{linked.event_id or 'at'}-whole-{key}.mp4"
    tiles = await with_sound(tiles_for(linked))
    return await stitch_whole(
        tiles, linked.window.start, linked.window.end, out, max_mb=UPLOAD_MAX_MB,
        sound=sound_camera(tiles, linked.camera),
    )  # fmt: skip
