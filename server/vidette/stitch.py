"""One video of several cameras at the same moment (ADR-0017, docs/other-cameras.md).

A mosaic in real time: one tile per camera, each showing that camera's clips at the
moment they were recorded, dark grey where the camera recorded nothing (asleep, or nothing
moved). The cameras' own on-screen clocks stay in the picture; nothing is drawn on top, so
no font is needed and a tile shows exactly what the camera recorded. Which tile is which
camera is said in the message that carries the video.

Landscape cameras are stacked in a column, portrait ones (a camera mounted on its side)
stand next to that column at its full height, so neither is shrunk to a sliver:

    two landscape, one portrait     one landscape, one portrait     three landscape
    +-----------+---+               +----------------+-----+        +-----------+
    | camera 1  |   |               |   camera 1     |  2  |        | camera 1  |
    +-----------+ 3 |               |                |     |        +-----------+
    | camera 2  |   |               +----------------+-----+        | camera 2  |
    +-----------+---+                                               +-----------+
                                                                    | camera 3  |
                                                                    +-----------+

15 frames a second, H.264. A video over `max_mb` is encoded again at a lower quality, and
if it is still too big it is cut into parts of equal length, each under the limit.
ffmpeg only.

Sound (ADR-0046): one camera's, the one the caller names (the event's own camera, else
the first that recorded any), silence where that camera recorded nothing or recorded
without sound. Several cameras' sound mixed would be noise.

The whole stay (`stitch_whole`, ADR-0046): what was recorded over however long a person
was there, back to back. One camera alone is 1080 pixels tall and its recorded pieces are
joined with a hard cut: no filler frames, its own on-screen clock tells the time.
Several cameras are a larger mosaic in which a camera that recorded nothing while
another did is dark, and stretches no camera recorded are cut out. A key frame every
six seconds; never encoded again at a lower quality: too big for one message, it is cut
into consecutive parts, each under the limit, each with the span of time it shows.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

from vidette.ffmpeg import MediaToolError, binary, run

logger = logging.getLogger(__name__)

FPS = 15
CRF = 30
CRF_SMALLER = 36
GAP_COLOUR = "0x1a1a1a"
MAX_TILES = 4
MAX_SECONDS = 180.0  # never a mosaic longer than this
TIMEOUT_S = 240.0
COLUMN_W = 640  # landscape tiles: 640×360 each, stacked
ROW_H = 640  # one landscape tile or none: everything this tall, side by side
AUDIO_RATE = 48000  # the sound track's rate whatever the camera sends (16 kHz is common)
AUDIO_BITRATE = "64k"
# the whole stay (stitch_whole)
WHOLE_CRF = 27
WHOLE_ONE_SCALE = 1080 / ROW_H  # one camera: 1920×1080 (landscape), 608×1080 (on its side)
WHOLE_MOSAIC_SCALE = 1.5  # several: tiles 960×540
WHOLE_KEY_S = 6.0  # a key frame this often: the parts are cut within this of their times
WHOLE_SPLIT_MARGIN = 0.85  # parts are planned at this share of the limit (bitrate varies)


@dataclass(frozen=True)
class Piece:
    path: Path
    started_at: float  # epoch seconds of the clip's first frame
    ended_at: float
    audio: bool = False  # the clip has a sound stream


@dataclass
class Tile:
    camera: str
    pieces: list[Piece] = field(default_factory=list)
    portrait: bool = False  # taller than wide as shown (a camera mounted on its side)


@dataclass(frozen=True)
class Cell:
    x: int
    y: int
    w: int
    h: int


def _even(value: float) -> int:
    return max(2, round(value / 2) * 2)


def arrange(portrait: list[bool], scale: float = 1.0) -> tuple[list[Cell], int, int]:
    """Where each tile goes, in the order given, and the canvas size (`scale` times the
    mosaic's own)."""
    landscape = [i for i, tall in enumerate(portrait) if not tall]
    upright = [i for i, tall in enumerate(portrait) if tall]
    column_w, tile_h, row_h = _even(COLUMN_W * scale), _even(360 * scale), _even(ROW_H * scale)
    cells: dict[int, Cell] = {}
    if len(landscape) >= 2:
        height = tile_h * len(landscape)
        for row, i in enumerate(landscape):
            cells[i] = Cell(0, row * tile_h, column_w, tile_h)
        x = column_w
    else:
        height = row_h
        x = 0
        for i in landscape:
            cells[i] = Cell(0, 0, _even(row_h * 16 / 9), row_h)
            x = cells[i].w
    for i in upright:
        width = _even(height * 9 / 16)
        cells[i] = Cell(x, 0, width, height)
        x += width
    return [cells[i] for i in range(len(portrait))], x, height


@dataclass(frozen=True)
class Stitched:
    files: list[Path]  # one video, or its parts in order
    start: float
    end: float
    cameras: list[str]  # the tiles' cameras, in the order of `cells`
    cells: list[Cell]  # where each camera's tile is
    width: int
    height: int
    size_mb: float
    # each file's [start, end] in epoch seconds (the parts of a whole stay); empty for a
    # mosaic, whose parts are just "1 of 2"
    spans: list[tuple[float, float]] = field(default_factory=list)
    sound: bool = False  # it has a sound track
    # stretches of [start, end] left out of a whole stay: nothing was recorded (one
    # camera), or no camera recorded anything (several)
    skipped: list[tuple[float, float]] = field(default_factory=list)

    def place(self, index: int) -> tuple[str, str]:
        """Where tile `index` is: (left|right|middle, top|bottom|full)."""
        cell = self.cells[index]
        across = "left" if cell.x == 0 else "right"
        if len({c.x for c in self.cells}) == 1:
            across = "middle"
        down = "full" if cell.h >= self.height else "top" if cell.y == 0 else "bottom"
        return across, down


def _cell(label: str, cell: Cell) -> str:
    return (
        f"fps={FPS},scale=w={cell.w}:h={cell.h}:force_original_aspect_ratio=decrease,"
        f"pad={cell.w}:{cell.h}:(ow-iw)/2:(oh-ih)/2:color={GAP_COLOUR},setsar=1,"
        f"format=yuv420p[{label}]"
    )


def _gap(seconds: float, label: str, cell: Cell) -> str:
    return (
        f"color=c={GAP_COLOUR}:s={cell.w}x{cell.h}:r={FPS}:d={seconds:.3f},"
        f"setsar=1,format=yuv420p[{label}]"
    )


_AUDIO_FORMAT = f"aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=mono"


def _voice(index: int, seconds: float, label: str) -> str:
    """One clip's sound, exactly `seconds` long (padded with silence if it is short)."""
    return (
        f"[{index}:a:0]asetpts=PTS-STARTPTS,aresample={AUDIO_RATE},{_AUDIO_FORMAT},"
        f"apad,atrim=duration={seconds:.3f}[{label}]"
    )


def _silence(seconds: float, label: str) -> str:
    return f"anullsrc=r={AUDIO_RATE}:cl=mono,atrim=duration={seconds:.3f},{_AUDIO_FORMAT}[{label}]"


def plan(
    tiles: list[Tile],
    start: float,
    end: float,
    *,
    scale: float = 1.0,
    sound: str | None = None,
    keep: bool = False,
    join: bool = False,
) -> tuple[list[str], str, list[str], list[Cell], int, int]:
    """ffmpeg input arguments, the filter graph and the tile order, for a mosaic of
    `tiles` over [start, end] (pure: no ffmpeg runs here). Tiles with nothing in the
    window are left out, unless `keep` (every tile, dark when it has nothing: the
    stretches of one mosaic must all have the same tiles). With `sound` (a camera), the
    graph also has `[aout]`: that camera's sound, silence where it has none. `join` with a
    single camera: its recorded pieces back to back, nothing between them (the output
    lasts as long as they do, `recorded_length`)."""
    shown = (
        tiles[:MAX_TILES]
        if keep
        else [
            t for t in tiles
            if any(min(p.ended_at, end) - max(p.started_at, start) >= 0.2 for p in t.pieces)
        ][:MAX_TILES]
    )  # fmt: skip
    cells, width, height = arrange([t.portrait for t in shown], scale)
    if join and len(shown) == 1:
        joined_inputs, joined_graph = _joined(shown[0], cells[0], start, end, sound=sound)
        return joined_inputs, joined_graph, [shown[0].camera], cells, width, height
    inputs: list[str] = []
    graph: list[str] = []
    voice: list[str] = []
    index = 0
    for number, (tile, cell) in enumerate(zip(shown, cells, strict=True)):
        parts: list[str] = []
        voiced = sound is not None and tile.camera == sound and any(p.audio for p in tile.pieces)
        cursor = start
        for k, piece in enumerate(sorted(tile.pieces, key=lambda p: p.started_at)):
            begin, finish = max(piece.started_at, cursor), min(piece.ended_at, end)
            if finish - begin < 0.2:
                continue
            if begin - cursor >= 0.05:
                label = f"t{number}g{k}"
                graph.append(_gap(begin - cursor, label, cell))
                parts.append(f"[{label}]")
                if voiced:
                    graph.append(_silence(begin - cursor, f"a{label}"))
                    voice.append(f"[a{label}]")
            inputs += [
                "-ss", f"{begin - piece.started_at:.3f}", "-t", f"{finish - begin:.3f}",
                "-i", str(piece.path),
            ]  # fmt: skip
            label = f"t{number}p{k}"
            graph.append(f"[{index}:v]setpts=PTS-STARTPTS," + _cell(label, cell))
            parts.append(f"[{label}]")
            if voiced:
                said = (
                    _voice(index, finish - begin, f"a{label}")
                    if piece.audio
                    else _silence(finish - begin, f"a{label}")
                )
                graph.append(said)
                voice.append(f"[a{label}]")
            index += 1
            cursor = finish
        if end - cursor >= 0.05:
            label = f"t{number}end"
            graph.append(_gap(end - cursor, label, cell))
            parts.append(f"[{label}]")
            if voiced:
                graph.append(_silence(end - cursor, f"a{label}"))
                voice.append(f"[a{label}]")
        graph.append(f"{''.join(parts)}concat=n={len(parts)}:v=1:a=0[tile{number}]")
    if voice:
        graph.append(f"{''.join(voice)}concat=n={len(voice)}:v=0:a=1[aout]")
    if not shown:
        return [], "", [], [], 0, 0
    if len(shown) == 1:
        graph.append("[tile0]null[out]")
    else:
        places = "|".join(f"{c.x}_{c.y}" for c in cells)
        stacked = "".join(f"[tile{i}]" for i in range(len(shown)))
        graph.append(
            f"{stacked}xstack=inputs={len(shown)}:layout={places}:fill={GAP_COLOUR}[out]"
        )
    return inputs, ";".join(graph), [t.camera for t in shown], cells, width, height


def kept(tile: Tile, start: float, end: float) -> list[tuple[Piece, float, float]]:
    """The tile's pieces over [start, end] as (piece, from, to) in epoch seconds, in time
    order, each starting where the previous one ended when they overlap; pieces under
    0.2 s are left out (pure)."""
    found: list[tuple[Piece, float, float]] = []
    cursor = start
    for piece in sorted(tile.pieces, key=lambda p: p.started_at):
        begin, finish = max(piece.started_at, cursor), min(piece.ended_at, end)
        if finish - begin < 0.2:
            continue
        found.append((piece, begin, finish))
        cursor = finish
    return found


def recorded_length(tile: Tile, start: float, end: float) -> float:
    return sum(finish - begin for _piece, begin, finish in kept(tile, start, end))


def _joined(
    tile: Tile, cell: Cell, start: float, end: float, *, sound: str | None
) -> tuple[list[str], str]:
    """One camera's recorded pieces back to back: each piece's picture and sound go into
    the concat together, so the sound stays with its picture across every cut."""
    voiced = sound == tile.camera and any(p.audio for p in tile.pieces)
    inputs: list[str] = []
    graph: list[str] = []
    pairs: list[str] = []
    pieces = kept(tile, start, end)
    for index, (piece, begin, finish) in enumerate(pieces):
        inputs += [
            "-ss", f"{begin - piece.started_at:.3f}", "-t", f"{finish - begin:.3f}",
            "-i", str(piece.path),
        ]  # fmt: skip
        graph.append(f"[{index}:v]setpts=PTS-STARTPTS," + _cell(f"v{index}", cell))
        pairs.append(f"[v{index}]")
        if voiced:
            graph.append(
                _voice(index, finish - begin, f"a{index}")
                if piece.audio
                else _silence(finish - begin, f"a{index}")
            )
            pairs.append(f"[a{index}]")
    count = len(pieces)
    tail = f"concat=n={count}:v=1:a=1[out][aout]" if voiced else f"concat=n={count}:v=1:a=0[out]"
    graph.append("".join(pairs) + tail)
    return inputs, ";".join(graph)


def covered(tiles: list[Tile], start: float, end: float) -> list[tuple[float, float]]:
    """The stretches of [start, end] some tile recorded (pure): the union of their
    pieces, in time order."""
    spans = sorted(
        (max(p.started_at, start), min(p.ended_at, end))
        for t in tiles
        for p in t.pieces
        if min(p.ended_at, end) - max(p.started_at, start) >= 0.2
    )
    merged: list[tuple[float, float]] = []
    for began, ended in spans:
        if merged and began <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ended))
        else:
            merged.append((began, ended))
    return merged


def to_clock(stretches: list[tuple[float, float]], at: float) -> float:
    """Where `at` seconds into a video of `stretches` played back to back is on the clock
    (pure)."""
    for began, ended in stretches:
        if at <= ended - began:
            return began + at
        at -= ended - began
    return stretches[-1][1] if stretches else at


def _between(stretches: list[tuple[float, float]], start: float, end: float
             ) -> list[tuple[float, float]]:  # fmt: skip
    """What `stretches` leave out of [start, end]."""
    out: list[tuple[float, float]] = []
    cursor = start
    for began, ended in stretches:
        if began - cursor >= 0.05:
            out.append((cursor, began))
        cursor = max(cursor, ended)
    if end - cursor >= 0.05:
        out.append((cursor, end))
    return out


async def _concat(files: list[Path], out: Path) -> None:
    """Join encoded videos with the same settings into one (stream copy)."""
    listing = out.with_name(out.name + ".ffconcat")
    lines = ["ffconcat version 1.0"] + [
        "file '" + str(f.resolve()).replace("'", "'\\''") + "'" for f in files
    ]
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        code, _out, err = await run(
            [
                binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
                "-movflags", "+faststart", str(out),
            ],
            timeout=TIMEOUT_S,
        )  # fmt: skip
    finally:
        listing.unlink(missing_ok=True)
    if code != 0 or not out.is_file():
        raise MediaToolError(f"ffmpeg could not join the stretches: {err.strip()[-300:]}")


async def _encode(
    inputs: list[str],
    graph: str,
    out: Path,
    *,
    crf: int,
    duration: float,
    key_every: int | None = None,
    timeout: float = TIMEOUT_S,
) -> None:
    sound = (
        ["-map", "[aout]", "-c:a", "aac", "-b:a", AUDIO_BITRATE]
        if "[aout]" in graph
        else ["-an"]
    )
    keys = ["-g", str(key_every), "-keyint_min", str(key_every)] if key_every else []
    args = [
        binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        *inputs, "-filter_complex", graph, "-map", "[out]", *sound, "-t", f"{duration:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
        *keys, "-movflags", "+faststart", str(out),
    ]  # fmt: skip
    code, _out, err = await run(args, timeout=timeout)
    if code != 0 or not out.is_file():
        raise MediaToolError(f"ffmpeg could not stitch the clips: {err.strip()[-300:]}")


async def _split(video: Path, parts: int, duration: float) -> list[Path]:
    files: list[Path] = []
    length = duration / parts
    for n in range(parts):
        out = video.with_name(f"{video.stem}-{n + 1}{video.suffix}")
        code, _o, err = await run(
            [
                binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{n * length:.3f}", "-t", f"{length:.3f}", "-i", str(video),
                "-c", "copy", "-movflags", "+faststart", str(out),
            ],
            timeout=TIMEOUT_S,
        )  # fmt: skip
        if code != 0 or not out.is_file():
            raise MediaToolError(f"ffmpeg could not cut the mosaic: {err.strip()[-200:]}")
        files.append(out)
    return files


async def stitch(
    tiles: list[Tile],
    start: float,
    end: float,
    out: Path,
    *,
    max_mb: float = 19.0,
    sound: str | None = None,
) -> Stitched:
    """Encode the mosaic of `tiles` over [start, end] to `out` (an .mp4), with the sound
    of camera `sound` when it has any. Raises MediaToolError when ffmpeg is missing or
    fails, ValueError when nothing to show."""
    end = min(end, start + MAX_SECONDS)
    inputs, graph, cameras, cells, width, height = plan(tiles, start, end, sound=sound)
    if not cameras:
        raise ValueError("no camera recorded anything in that window")
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = end - start
    await _encode(inputs, graph, out, crf=CRF, duration=duration)
    size = out.stat().st_size / 1_000_000
    if size > max_mb:
        logger.info("mosaic %.1f MB over %.0f MB: encoding again smaller", size, max_mb)
        await _encode(inputs, graph, out, crf=CRF_SMALLER, duration=duration)
        size = out.stat().st_size / 1_000_000
    files = [out]
    if size > max_mb:
        parts = int(size // max_mb) + 1
        files = await _split(out, parts, duration)
    return Stitched(
        files, start, end, cameras, cells, width, height, round(size, 1),
        sound="[aout]" in graph,
    )  # fmt: skip


async def stitch_whole(
    tiles: list[Tile],
    start: float,
    end: float,
    out: Path,
    *,
    max_mb: float,
    sound: str | None = None,
) -> Stitched:
    """The whole stay over [start, end] (no MAX_SECONDS), only what was recorded: one
    camera at 1080 pixels, its pieces back to back; several as a larger mosaic over the
    stretches some camera recorded, dark only for a camera with nothing while another
    has something. With the sound of camera `sound`. Over `max_mb` it is cut into
    consecutive parts under the limit (never encoded again smaller), each with the span
    of time it shows in `spans`; what was left out is in `skipped`. Raises MediaToolError
    when ffmpeg is missing or fails, ValueError when nothing to show."""
    shown = [
        t for t in tiles
        if any(min(p.ended_at, end) - max(p.started_at, start) >= 0.2 for p in t.pieces)
    ][:MAX_TILES]  # fmt: skip
    if not shown:
        raise ValueError("no camera recorded anything in that window")
    out.parent.mkdir(parents=True, exist_ok=True)
    key_every = int(FPS * WHOLE_KEY_S)
    if len(shown) == 1:
        stretches = [(b, f) for _p, b, f in kept(shown[0], start, end)]
        inputs, graph, cameras, cells, width, height = plan(
            shown, start, end, scale=WHOLE_ONE_SCALE, sound=sound, join=True
        )
        length = sum(f - b for b, f in stretches)
        await _encode(
            inputs, graph, out, crf=WHOLE_CRF, duration=length, key_every=key_every,
            timeout=max(TIMEOUT_S, length * 1.5),
        )  # fmt: skip
    else:
        stretches = covered(shown, start, end)
        length = sum(f - b for b, f in stretches)
        pieces: list[Path] = []
        graph = ""
        cameras, cells, width, height = [], [], 0, 0
        try:
            for n, (began, ended) in enumerate(stretches):
                inputs, graph, cameras, cells, width, height = plan(
                    shown, began, ended, scale=WHOLE_MOSAIC_SCALE, sound=sound, keep=True
                )
                piece = out.with_name(f"{out.stem}.s{n}{out.suffix}")
                await _encode(
                    inputs, graph, piece, crf=WHOLE_CRF, duration=ended - began,
                    key_every=key_every, timeout=max(TIMEOUT_S, (ended - began) * 1.5),
                )  # fmt: skip
                pieces.append(piece)
            if len(pieces) == 1:
                pieces[0].replace(out)
            else:
                await _concat(pieces, out)
        finally:
            for piece in pieces:
                piece.unlink(missing_ok=True)
    size = out.stat().st_size / 1_000_000
    files, spans = [out], [(stretches[0][0], stretches[-1][1])]
    if size > max_mb:
        files, offsets = await _split_fitting(out, 0.0, length, size, max_mb)
        spans = [(to_clock(stretches, a), to_clock(stretches, b)) for a, b in offsets]
        out.unlink(missing_ok=True)
    return Stitched(
        files, start, end, cameras, cells, width, height, round(size, 1), spans=spans,
        sound="[aout]" in graph, skipped=_between(stretches, start, end),
    )  # fmt: skip


def part_count(size_mb: float, max_mb: float) -> int:
    """How many equal parts a video of `size_mb` is planned in, so each stays under
    `max_mb` though its bitrate varies."""
    return max(2, math.ceil(size_mb / (max_mb * WHOLE_SPLIT_MARGIN)))


async def _split_fitting(
    video: Path, start: float, duration: float, size_mb: float, max_mb: float
) -> tuple[list[Path], list[tuple[float, float]]]:
    """Cut `video` into consecutive parts each under `max_mb`, one more part each time a
    part comes out too big (at most three more tries)."""
    parts = part_count(size_mb, max_mb)
    for _try in range(4):
        files = await _split(video, parts, duration)
        if all(f.stat().st_size / 1_000_000 <= max_mb for f in files):
            length = duration / parts
            spans = [(start + n * length, start + (n + 1) * length) for n in range(parts)]
            return files, spans
        for f in files:
            f.unlink(missing_ok=True)
        parts += 1
    raise MediaToolError(f"{video.name} does not fit {max_mb:.0f} MB parts")
